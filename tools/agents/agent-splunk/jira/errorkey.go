package jira

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"net/url"
	"regexp"
	"strings"
)

// Deterministic issue keys for the errors the agent files.
//
// The model only extracts the raw attributes of an error group (origin, method,
// status, request path, distribution base path, error signature). Everything that
// decides whether two error groups are the same issue is computed here, so the
// result does not depend on how the model phrases a search or normalizes a path.
//
// Two keys are derived and stored on the Jira issue as labels:
//   - the issue key label (splunk-key-<hash>): origin + method + status + normalized path
//   - the signature label (splunk-sig-<hash>): origin + error type + normalized message
//
// The signature groups one code bug that surfaces on many paths (for example the
// same exception on every Copr distribution) into a single issue.

const (
	keyLabelPrefix = "splunk-key-"
	sigLabelPrefix = "splunk-sig-"
	// contentPathPrefix is the content app prefix; the next segment is the domain,
	// followed by the distribution base path.
	contentPathPrefix = "/api/pulp-content/"
	maxMessageLength  = 300
)

// validOrigins are the hops that can emit an error, see skills/trace-requests.md.
var validOrigins = map[string]struct{}{
	"pulp-api":     {},
	"pulp-content": {},
	"nsgw":         {},
	"akamai-edge":  {},
	"unknown":      {},
}

var (
	uuidRe        = regexp.MustCompile(`(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`)
	segUUIDRe     = regexp.MustCompile(`(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
	segNumericRe  = regexp.MustCompile(`^[0-9]+$`)
	segDigestRe   = regexp.MustCompile(`(?i)^(sha(256|384|512):)?[0-9a-f]{32,}$`)
	placeholderRe = regexp.MustCompile(`^<[^<>/]+>$`)
	hexRe         = regexp.MustCompile(`(?i)\b0x[0-9a-f]+\b|\b[0-9a-f]{8,}\b`)
	numberRe      = regexp.MustCompile(`\b[0-9]+(\.[0-9]+)*\b`)
	spaceRe       = regexp.MustCompile(`\s+`)

	// Redaction of credentials that could appear in an exception message, applied before
	// the message is hashed or written into an issue.
	authSchemeRe = regexp.MustCompile(`(?i)\b(bearer|basic|token)\s+[a-z0-9._~+/=-]{8,}`)
	secretKVRe   = regexp.MustCompile(`(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|authorization|x-rh-identity|x-akamai-origin-secret)\b(["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)`)
	urlCredsRe   = regexp.MustCompile(`://[^/\s:@]+:[^/\s@]+@`)
	longTokenRe  = regexp.MustCompile(`[A-Za-z0-9+_-]{32,}={0,2}`)
)

// ErrorKey holds the normalized attributes of an error group and the labels derived from them.
type ErrorKey struct {
	Origin         string `json:"origin"`
	Method         string `json:"method"`
	Status         int    `json:"status"`
	NormalizedPath string `json:"normalized_path"`
	KeyLabel       string `json:"key_label"`
	// SummaryPrefix is the "[origin] [METHOD] [status] <path>" prefix of the issue summary.
	SummaryPrefix string `json:"summary_prefix"`

	ErrorType         string `json:"error_type,omitempty"`
	NormalizedMessage string `json:"normalized_message,omitempty"`
	// SignatureLabel is empty when the error has no usable signature.
	SignatureLabel string `json:"signature_label,omitempty"`
}

// ErrorKeyInput is the raw data the model extracts from the analysis.
type ErrorKeyInput struct {
	Origin       string `json:"origin"`
	Method       string `json:"method"`
	Status       int    `json:"status"`
	Path         string `json:"path"`
	BasePath     string `json:"base_path"`
	ErrorType    string `json:"error_type"`
	ErrorMessage string `json:"error_message"`
}

// BuildErrorKey validates the input and computes the issue key and signature labels.
func BuildErrorKey(in ErrorKeyInput) (ErrorKey, error) {
	origin := strings.ToLower(strings.TrimSpace(in.Origin))
	if _, ok := validOrigins[origin]; !ok {
		return ErrorKey{}, fmt.Errorf("invalid origin %q: must be one of pulp-api, pulp-content, nsgw, akamai-edge, unknown", in.Origin)
	}
	method := strings.ToUpper(strings.TrimSpace(in.Method))
	if method == "" {
		return ErrorKey{}, fmt.Errorf("method is required")
	}
	if in.Status < 100 || in.Status > 599 {
		return ErrorKey{}, fmt.Errorf("invalid HTTP status code %d", in.Status)
	}
	path, err := NormalizePath(in.Path, in.BasePath)
	if err != nil {
		return ErrorKey{}, err
	}

	k := ErrorKey{
		Origin:         origin,
		Method:         method,
		Status:         in.Status,
		NormalizedPath: path,
		KeyLabel:       keyLabelPrefix + shortHash(fmt.Sprintf("%s|%s|%d|%s", origin, method, in.Status, path)),
		SummaryPrefix:  fmt.Sprintf("[%s] [%s] [%d] %s", origin, method, in.Status, path),
	}

	errType := strings.TrimSpace(in.ErrorType)
	msg := NormalizeMessage(errType, in.ErrorMessage)
	// A signature needs both a type and a message: a bare type (e.g. "TimeoutError")
	// is too generic and would merge unrelated problems into one issue.
	if errType != "" && msg != "" {
		k.ErrorType = errType
		k.NormalizedMessage = msg
		k.SignatureLabel = sigLabelPrefix + shortHash(fmt.Sprintf("%s|%s|%s", origin, errType, msg))
	}
	return k, nil
}

// NormalizePath applies the issue key path rules:
//   - drop the scheme, host and query string;
//   - content paths (/api/pulp-content/<domain>/<base_path>/...) keep the domain and the
//     distribution base path literal; anything after the base path becomes <file>;
//   - in other paths, generated identifiers become placeholders: numeric -> <id>,
//     UUID -> <uuid>, hex digest or sha256:... -> <digest>; every other segment stays literal.
//
// A trailing slash is kept: a directory listing and a file are different endpoints.
func NormalizePath(rawPath, basePath string) (string, error) {
	p := strings.TrimSpace(rawPath)
	if p == "" {
		return "", fmt.Errorf("path is required")
	}
	if strings.Contains(p, "://") {
		u, err := url.Parse(p)
		if err != nil {
			return "", fmt.Errorf("parse path %q: %w", rawPath, err)
		}
		p = u.Path
	}
	if i := strings.IndexAny(p, "?#"); i >= 0 {
		p = p[:i]
	}
	if !strings.HasPrefix(p, "/") {
		p = "/" + p
	}
	trailingSlash := strings.HasSuffix(p, "/") && p != "/"
	segments := splitSegments(p)

	if strings.HasPrefix(p, contentPathPrefix) {
		return normalizeContentPath(segments, basePath, trailingSlash)
	}

	for i, s := range segments {
		segments[i] = normalizeSegment(s)
	}
	return joinSegments(segments, trailingSlash), nil
}

func normalizeContentPath(segments []string, basePath string, trailingSlash bool) (string, error) {
	// segments: ["api", "pulp-content", <domain>, <base path...>, <file...>]
	const prefixLen = 3
	if len(segments) < prefixLen {
		return joinSegments(segments, trailingSlash), nil
	}
	rest := segments[prefixLen:]
	base := splitSegments(basePath)

	if len(base) == 0 {
		// Without a base path there is no way to tell where the base path ends and a file
		// or subdirectory starts, so the same distribution could get several keys.
		if len(rest) > 0 {
			return "", fmt.Errorf("base_path is required for content paths (%s): "+
				"pass the distribution base path that follows the domain", joinSegments(segments, false))
		}
		return joinSegments(segments, trailingSlash), nil
	}
	if len(base) > len(rest) || !equalSegments(rest[:len(base)], base) {
		return "", fmt.Errorf("base_path %q is not a prefix of the path after the domain (%q)",
			basePath, strings.Join(rest, "/"))
	}

	out := append([]string{}, segments[:prefixLen+len(base)]...)
	if len(rest) > len(base) {
		// Anything below the base path (a file, or a subdirectory such as repodata/) is <file>.
		return joinSegments(append(out, "<file>"), false), nil
	}
	return joinSegments(out, trailingSlash), nil
}

func normalizeSegment(s string) string {
	switch {
	case placeholderRe.MatchString(s):
		return s
	case segNumericRe.MatchString(s):
		return "<id>"
	case segUUIDRe.MatchString(s):
		return "<uuid>"
	case segDigestRe.MatchString(s):
		return "<digest>"
	}
	return s
}

// NormalizeMessage strips the variable parts of an error message (ids, digests,
// addresses, numbers) so that the same bug yields the same signature on every occurrence.
func NormalizeMessage(errType, msg string) string {
	m := strings.TrimSpace(msg)
	if errType != "" {
		m = strings.TrimSpace(strings.TrimPrefix(m, errType+":"))
	}
	m = redactSecrets(m)
	m = uuidRe.ReplaceAllString(m, "<uuid>")
	m = hexRe.ReplaceAllString(m, "<hex>")
	m = numberRe.ReplaceAllString(m, "<n>")
	m = strings.ToLower(spaceRe.ReplaceAllString(m, " "))
	if len(m) > maxMessageLength {
		m = m[:maxMessageLength]
	}
	return m
}

// redactSecrets replaces credentials (auth headers, key=value secrets, URL user info and
// long opaque tokens) with <redacted>.
func redactSecrets(m string) string {
	m = urlCredsRe.ReplaceAllString(m, "://<redacted>@")
	m = authSchemeRe.ReplaceAllString(m, "$1 <redacted>")
	m = secretKVRe.ReplaceAllString(m, "$1$2<redacted>")
	return longTokenRe.ReplaceAllString(m, "<redacted>")
}

func splitSegments(p string) []string {
	var out []string
	for s := range strings.SplitSeq(p, "/") {
		if s != "" {
			out = append(out, s)
		}
	}
	return out
}

func joinSegments(segments []string, trailingSlash bool) string {
	p := "/" + strings.Join(segments, "/")
	if trailingSlash && len(segments) > 0 {
		p += "/"
	}
	return p
}

func equalSegments(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func shortHash(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])[:12]
}
