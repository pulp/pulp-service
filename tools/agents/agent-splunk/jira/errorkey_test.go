package jira

import (
	"strings"
	"testing"
)

func TestNormalizePath(t *testing.T) {
	tests := []struct {
		name     string
		path     string
		basePath string
		want     string
		wantErr  string
	}{
		{
			name:    "copr directory listing without base path",
			path:    "/api/pulp-content/public-copr/@copr/copr-dev/fedora-41-x86_64-devel/",
			wantErr: "base_path is required",
		},
		{
			name:    "content subdirectory without base path",
			path:    "/api/pulp-content/copr/fedora-41/repodata/",
			wantErr: "base_path is required",
		},
		{
			name: "content domain root without base path",
			path: "/api/pulp-content/copr/",
			want: "/api/pulp-content/copr/",
		},
		{
			name:     "copr directory listing with base path",
			path:     "/api/pulp-content/public-copr/frankb/libvirt/rhel+epel-10-x86_64-devel/",
			basePath: "/frankb/libvirt/rhel+epel-10-x86_64-devel/",
			want:     "/api/pulp-content/public-copr/frankb/libvirt/rhel+epel-10-x86_64-devel/",
		},
		{
			name:     "content file below the base path",
			path:     "https://packages.redhat.com/api/pulp-content/public-copr/frostyx/hello/fedora-40-x86_64/repodata/ab12-other.xml.gz?x=1",
			basePath: "frostyx/hello/fedora-40-x86_64",
			want:     "/api/pulp-content/public-copr/frostyx/hello/fedora-40-x86_64/<file>",
		},
		{
			name:     "content subdirectory below the base path",
			path:     "/api/pulp-content/copr/fedora-41/repodata/",
			basePath: "fedora-41",
			want:     "/api/pulp-content/copr/fedora-41/<file>",
		},
		{
			name:     "base path segments stay literal even if they look generated",
			path:     "/api/pulp-content/public-copr/@theforeman/client-3.19-staging-scratch-0199a1b2-1111-2222-3333-444455556666/rhel-9-x86_64/",
			basePath: "@theforeman/client-3.19-staging-scratch-0199a1b2-1111-2222-3333-444455556666/rhel-9-x86_64",
			want:     "/api/pulp-content/public-copr/@theforeman/client-3.19-staging-scratch-0199a1b2-1111-2222-3333-444455556666/rhel-9-x86_64/",
		},
		{
			name:    "content file without base path",
			path:    "/api/pulp-content/copr/fedora-41/Packages/f/foo-1.0.rpm",
			wantErr: "base_path is required",
		},
		{
			name:     "base path that is not a prefix",
			path:     "/api/pulp-content/copr/fedora-41/Packages/f/foo-1.0.rpm",
			basePath: "epel-9",
			wantErr:  "not a prefix",
		},
		{
			name: "api path with uuid",
			path: "/api/pulp/acme/api/v3/repositories/rpm/rpm/0199a1b2-1111-2222-3333-444455556666/modify/",
			want: "/api/pulp/acme/api/v3/repositories/rpm/rpm/<uuid>/modify/",
		},
		{
			name: "numeric id and digest",
			path: "/v2/acme/myimage/blobs/sha256:" + strings.Repeat("ab12", 16),
			want: "/v2/acme/myimage/blobs/<digest>",
		},
		{
			name: "numeric segment",
			path: "/api/pulp/acme/api/v3/tasks/12345/",
			want: "/api/pulp/acme/api/v3/tasks/<id>/",
		},
		{
			name: "existing placeholders are kept",
			path: "/api/pulp/acme/api/v3/repositories/rpm/rpm/<uuid>/modify/",
			want: "/api/pulp/acme/api/v3/repositories/rpm/rpm/<uuid>/modify/",
		},
		{
			name: "duplicate slashes and missing leading slash",
			path: "api//pulp/acme/api/v3/status",
			want: "/api/pulp/acme/api/v3/status",
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := NormalizePath(tt.path, tt.basePath)
			if tt.wantErr != "" {
				if err == nil || !strings.Contains(err.Error(), tt.wantErr) {
					t.Fatalf("NormalizePath() error = %v, want error containing %q", err, tt.wantErr)
				}
				return
			}
			if err != nil {
				t.Fatalf("NormalizePath() unexpected error: %v", err)
			}
			if got != tt.want {
				t.Errorf("NormalizePath() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestBuildErrorKeyIsDeterministic(t *testing.T) {
	a := ErrorKeyInput{Origin: "pulp-content", Method: "GET", Status: 500, Path: "/api/pulp-content/copr/fedora-41/Packages/a/a.rpm", BasePath: "fedora-41"}
	b := ErrorKeyInput{Origin: " Pulp-Content ", Method: "get", Status: 500, Path: "/api/pulp-content/copr/fedora-41/Packages/b/b.rpm", BasePath: "/fedora-41/"}
	ka, err := BuildErrorKey(a)
	if err != nil {
		t.Fatal(err)
	}
	kb, err := BuildErrorKey(b)
	if err != nil {
		t.Fatal(err)
	}
	if ka.KeyLabel != kb.KeyLabel {
		t.Errorf("same issue key produced different labels: %s vs %s", ka.KeyLabel, kb.KeyLabel)
	}
	if !strings.HasPrefix(ka.KeyLabel, keyLabelPrefix) || len(ka.KeyLabel) != len(keyLabelPrefix)+12 {
		t.Errorf("unexpected key label format %q", ka.KeyLabel)
	}
	if ka.SummaryPrefix != "[pulp-content] [GET] [500] /api/pulp-content/copr/fedora-41/<file>" {
		t.Errorf("unexpected summary prefix %q", ka.SummaryPrefix)
	}
	if ka.SignatureLabel != "" {
		t.Errorf("no error signature given, got signature label %q", ka.SignatureLabel)
	}

	for _, other := range []ErrorKeyInput{
		{Origin: "pulp-content", Method: "GET", Status: 504, Path: a.Path, BasePath: a.BasePath},
		{Origin: "pulp-content", Method: "HEAD", Status: 500, Path: a.Path, BasePath: a.BasePath},
		{Origin: "nsgw", Method: "GET", Status: 500, Path: a.Path, BasePath: a.BasePath},
		{Origin: "pulp-content", Method: "GET", Status: 500, Path: "/api/pulp-content/copr/epel-9/Packages/a/a.rpm", BasePath: "epel-9"},
	} {
		k, err := BuildErrorKey(other)
		if err != nil {
			t.Fatal(err)
		}
		if k.KeyLabel == ka.KeyLabel {
			t.Errorf("different issue key %s got the same label as %s", k.SummaryPrefix, ka.SummaryPrefix)
		}
	}
}

// The UnboundLocalError bug was filed as one issue per Copr distribution
// (PULP-2809, PULP-2817, ...). They must share the signature label.
func TestBuildErrorKeySignatureGroupsPaths(t *testing.T) {
	const msg = "cannot access local variable '_' where it is not associated with a value"
	k1, err := BuildErrorKey(ErrorKeyInput{
		Origin: "pulp-content", Method: "GET", Status: 500,
		Path:      "/api/pulp-content/public-copr/@copr/copr-dev/fedora-41-x86_64-devel/",
		BasePath:  "@copr/copr-dev/fedora-41-x86_64-devel",
		ErrorType: "UnboundLocalError", ErrorMessage: msg,
	})
	if err != nil {
		t.Fatal(err)
	}
	k2, err := BuildErrorKey(ErrorKeyInput{
		Origin: "pulp-content", Method: "GET", Status: 500,
		Path:      "/api/pulp-content/public-copr/frankb/libvirt/rhel+epel-10-x86_64-devel/",
		BasePath:  "frankb/libvirt/rhel+epel-10-x86_64-devel",
		ErrorType: "UnboundLocalError", ErrorMessage: "UnboundLocalError: " + strings.ToUpper(msg[:1]) + msg[1:] + "  ",
	})
	if err != nil {
		t.Fatal(err)
	}
	if k1.KeyLabel == k2.KeyLabel {
		t.Fatal("different paths must have different key labels")
	}
	if k1.SignatureLabel == "" || k1.SignatureLabel != k2.SignatureLabel {
		t.Errorf("same bug must share the signature label: %q vs %q", k1.SignatureLabel, k2.SignatureLabel)
	}

	k3, err := BuildErrorKey(ErrorKeyInput{
		Origin: "pulp-content", Method: "GET", Status: 500, Path: k1.NormalizedPath,
		BasePath:  "@copr/copr-dev/fedora-41-x86_64-devel",
		ErrorType: "KeyError", ErrorMessage: "'foo'",
	})
	if err != nil {
		t.Fatal(err)
	}
	if k3.SignatureLabel == k1.SignatureLabel {
		t.Error("different exceptions must have different signature labels")
	}
}

func TestBuildErrorKeySignatureNeedsTypeAndMessage(t *testing.T) {
	for _, in := range []ErrorKeyInput{
		{ErrorType: "TimeoutError"},
		{ErrorMessage: "something failed"},
		{ErrorType: "TimeoutError", ErrorMessage: "TimeoutError:"},
	} {
		in.Origin, in.Method, in.Status, in.Path = "pulp-api", "GET", 500, "/api/pulp/acme/api/v3/tasks/"
		k, err := BuildErrorKey(in)
		if err != nil {
			t.Fatal(err)
		}
		if k.SignatureLabel != "" {
			t.Errorf("BuildErrorKey(%+v) signature label = %q, want none", in, k.SignatureLabel)
		}
	}
}

func TestBuildErrorKeyValidation(t *testing.T) {
	valid := ErrorKeyInput{Origin: "pulp-api", Method: "GET", Status: 500, Path: "/api/pulp/acme/api/v3/tasks/"}
	tests := []struct {
		name   string
		mutate func(*ErrorKeyInput)
	}{
		{"bad origin", func(in *ErrorKeyInput) { in.Origin = "pulp-worker" }},
		{"no method", func(in *ErrorKeyInput) { in.Method = " " }},
		{"bad status", func(in *ErrorKeyInput) { in.Status = 5 }},
		{"no path", func(in *ErrorKeyInput) { in.Path = "" }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			in := valid
			tt.mutate(&in)
			if _, err := BuildErrorKey(in); err == nil {
				t.Errorf("BuildErrorKey(%+v) expected an error", in)
			}
		})
	}
}

func TestNormalizeMessage(t *testing.T) {
	a := NormalizeMessage("IntegrityError", "IntegrityError: duplicate key value (id)=(4242) for 0199a1b2-1111-2222-3333-444455556666 at 0x7f3a2b1c")
	b := NormalizeMessage("IntegrityError", "duplicate key value (id)=(17) for 0199a1b2-9999-2222-3333-444455556666 at 0x7f00ffee")
	if a != b {
		t.Errorf("variable parts not normalized:\n%q\n%q", a, b)
	}
	if !strings.Contains(a, "duplicate key value") {
		t.Errorf("message text lost: %q", a)
	}
	long := NormalizeMessage("E", strings.Repeat("word ", 200))
	if len(long) > maxMessageLength {
		t.Errorf("message not truncated: %d chars", len(long))
	}
}

func TestNormalizeMessageRedactsSecrets(t *testing.T) {
	secrets := []string{
		"s3cr3t-Passw0rd", "eyJhbGciOiJIUzI1NiJ9abcdefghijklmnopqrstuv", "AKIAIOSFODNN7EXAMPLEKEY12345678901",
		"hunter22", "dXNlcjpwYXNzd29yZA",
	}
	msgs := []string{
		"connection failed for postgres://pulp:s3cr3t-Passw0rd@db.internal:5432/pulp",
		"401 with header Authorization: Bearer eyJhbGciOiJIUzI1NiJ9abcdefghijklmnopqrstuv",
		"invalid aws_access_key=AKIAIOSFODNN7EXAMPLEKEY12345678901",
		`login rejected: password="hunter22"`,
		"bad credentials Basic dXNlcjpwYXNzd29yZA",
	}
	for i, m := range msgs {
		got := NormalizeMessage("Error", m)
		if strings.Contains(strings.ToLower(got), strings.ToLower(secrets[i])) {
			t.Errorf("NormalizeMessage(%q) = %q still contains the secret", m, got)
		}
		if !strings.Contains(got, "<redacted>") {
			t.Errorf("NormalizeMessage(%q) = %q has no <redacted> marker", m, got)
		}
	}

	// Ordinary messages and file paths are left alone.
	const plain = "cannot access local variable '_' where it is not associated with a value"
	if got := NormalizeMessage("UnboundLocalError", plain); got != plain {
		t.Errorf("plain message changed: %q", got)
	}
	if got := NormalizeMessage("FileNotFoundError", "/var/lib/pulp/media/artifact/aa/missing-file.rpm"); strings.Contains(got, "<redacted>") {
		t.Errorf("file path was redacted: %q", got)
	}
}
