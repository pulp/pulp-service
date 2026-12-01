package jira

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/tmc/langchaingo/llms"

	mcpClient "agent-splunk/mcp-client"
)

// Tools that file and update error issues using the deterministic keys from errorkey.go.
// The model never decides on its own whether an issue already exists: the lookup is a
// label (and legacy summary prefix) match done in Go, and jira_create_error_issue
// refuses to create an issue when one already matches.

const (
	// agentLabel is set on every issue the agent creates, with or without an error signature.
	agentLabel       = "agent-splunk"
	defaultIssueType = "Bug"
	defaultComponent = "services"
	triagedLabel     = "triaged"
	maxSummaryLength = 255
	searchPageSize   = 100
	maxSearchPages   = 10
)

// errorKeyProperties is the JSON schema shared by the error issue tools.
func errorKeyProperties() map[string]any {
	return map[string]any{
		"origin": map[string]any{
			"type":        "string",
			"enum":        []string{"pulp-api", "pulp-content", "nsgw", "akamai-edge", "unknown"},
			"description": "The hop that emitted the error, as determined by the request trace. \"unknown\" when the trace is unavailable.",
		},
		"method": map[string]any{
			"type":        "string",
			"description": "HTTP method, e.g. GET.",
		},
		"status": map[string]any{
			"type":        "integer",
			"description": "Exact HTTP status code, e.g. 500.",
		},
		"path": map[string]any{
			"type":        "string",
			"description": "The request path of a sample request, as logged (no need to normalize it).",
		},
		"base_path": map[string]any{
			"type": "string",
			"description": "For /api/pulp-content/<domain>/... paths: the distribution base path that follows the domain " +
				"(e.g. \"@copr/copr-dev/fedora-41-x86_64-devel\"). Required for every content path below the domain, " +
				"including a directory listing of the distribution itself.",
		},
		"error_type": map[string]any{
			"type": "string",
			"description": "Error signature type: the exception class from the Pulp traceback (e.g. \"UnboundLocalError\"), " +
				"or \"envoy:<flags>\" for nsgw errors (e.g. \"envoy:UH\"). Omit if the analysis has no error signature.",
		},
		"error_message": map[string]any{
			"type": "string",
			"description": "The exception message (e.g. \"cannot access local variable '_' where it is not associated with a value\"), " +
				"or the Envoy response details for nsgw errors (e.g. \"no_healthy_upstream\"). Omit if unknown.",
		},
	}
}

var errorKeyRequired = []string{"origin", "method", "status", "path"}

// issueRef is the compact view of an issue returned to the model.
type issueRef struct {
	Key     string   `json:"key"`
	Summary string   `json:"summary"`
	Status  string   `json:"status"`
	Labels  []string `json:"labels"`
	Created string   `json:"created,omitempty"`
	Triaged bool     `json:"triaged"`
	// project is the key of the issue's Jira project.
	project string
	// statusCategory is the Jira status category key (new, indeterminate, done).
	statusCategory string
}

type searchIssue struct {
	Key    string `json:"key"`
	Fields struct {
		Summary string   `json:"summary"`
		Labels  []string `json:"labels"`
		Created string   `json:"created"`
		Project struct {
			Key string `json:"key"`
		} `json:"project"`
		Status struct {
			Name           string `json:"name"`
			StatusCategory struct {
				Key string `json:"key"`
			} `json:"statusCategory"`
		} `json:"status"`
	} `json:"fields"`
}

func (s searchIssue) ref() issueRef {
	return issueRef{
		Key:            s.Key,
		Summary:        s.Fields.Summary,
		Status:         s.Fields.Status.Name,
		Labels:         s.Fields.Labels,
		Created:        s.Fields.Created,
		Triaged:        slices.Contains(s.Fields.Labels, triagedLabel),
		project:        s.Fields.Project.Key,
		statusCategory: s.Fields.Status.StatusCategory.Key,
	}
}

// matchesKey reports whether an issue is keyed on k: it carries the key label, or it is a
// legacy issue (filed before the labels existed) whose summary starts with the key prefix.
func matchesKey(r issueRef, k ErrorKey) bool {
	return slices.Contains(r.Labels, k.KeyLabel) ||
		r.Summary == k.SummaryPrefix || strings.HasPrefix(r.Summary, k.SummaryPrefix+":")
}

func matchesSignature(r issueRef, k ErrorKey) bool {
	return k.SignatureLabel != "" && slices.Contains(r.Labels, k.SignatureLabel)
}

// errorIssueMatches is the result of looking up the open issues for an error key.
type errorIssueMatches struct {
	KeyMatches       []issueRef `json:"key_matches"`
	SignatureMatches []issueRef `json:"signature_matches"`
}

// target returns the issue a new occurrence belongs to: the oldest key match, else the
// oldest signature match. ok is false when a new issue has to be created.
func (m errorIssueMatches) target() (ref issueRef, matchedBy string, ok bool) {
	if len(m.KeyMatches) > 0 {
		return m.KeyMatches[0], "key", true
	}
	if len(m.SignatureMatches) > 0 {
		return m.SignatureMatches[0], "signature", true
	}
	return issueRef{}, "", false
}

// findErrorIssues returns the open issues matching the key or the signature of k, oldest first.
func (c *Client) findErrorIssues(ctx context.Context, k ErrorKey) (errorIssueMatches, error) {
	var m errorIssueMatches
	labels := []string{jqlQuote(k.KeyLabel)}
	if k.SignatureLabel != "" {
		labels = append(labels, jqlQuote(k.SignatureLabel))
	}
	// reporter = currentUser() picks up legacy issues filed by the agent before the labels existed.
	jql := fmt.Sprintf("project = %s AND statusCategory != Done AND (labels in (%s) OR reporter = currentUser()) ORDER BY created ASC",
		jqlQuote(c.project()), strings.Join(labels, ", "))

	issues, err := c.searchAll(ctx, jql, []string{"summary", "status", "labels", "created"})
	if err != nil {
		return m, err
	}
	for _, issue := range issues {
		r := issue.ref()
		switch {
		case matchesKey(r, k):
			m.KeyMatches = append(m.KeyMatches, r)
		case matchesSignature(r, k):
			m.SignatureMatches = append(m.SignatureMatches, r)
		}
	}

	// Issues created earlier in this run may not be indexed by JQL search yet.
	c.mu.Lock()
	defer c.mu.Unlock()
	if r, ok := c.created[k.KeyLabel]; ok && !containsKey(m.KeyMatches, r.Key) {
		m.KeyMatches = append(m.KeyMatches, r)
	}
	if r, ok := c.created[k.SignatureLabel]; ok && k.SignatureLabel != "" &&
		!containsKey(m.KeyMatches, r.Key) && !containsKey(m.SignatureMatches, r.Key) {
		m.SignatureMatches = append(m.SignatureMatches, r)
	}
	return m, nil
}

func (c *Client) searchAll(ctx context.Context, jql string, fields []string) ([]searchIssue, error) {
	var all []searchIssue
	token := ""
	for range maxSearchPages {
		body := map[string]any{"jql": jql, "maxResults": searchPageSize, "fields": fields}
		if token != "" {
			body["nextPageToken"] = token
		}
		resp, err := c.doRequest(ctx, http.MethodPost, "/rest/api/3/search/jql", body)
		if err != nil {
			return nil, err
		}
		var page struct {
			Issues        []searchIssue `json:"issues"`
			NextPageToken string        `json:"nextPageToken"`
			IsLast        bool          `json:"isLast"`
		}
		if err := json.Unmarshal(resp, &page); err != nil {
			return nil, fmt.Errorf("parse Jira search response: %w", err)
		}
		all = append(all, page.Issues...)
		if page.IsLast || page.NextPageToken == "" {
			return all, nil
		}
		token = page.NextPageToken
	}
	// A partial result could miss the matching issue and lead to a duplicate: fail closed.
	return nil, fmt.Errorf("Jira search returned more than %d issues, refusing to treat a partial result as complete: %s",
		maxSearchPages*searchPageSize, jql)
}

func (c *Client) getIssueRef(ctx context.Context, issueKey string) (issueRef, error) {
	resp, err := c.doRequest(ctx, http.MethodGet,
		"/rest/api/3/issue/"+url.PathEscape(issueKey)+"?fields=summary,status,labels,created,project", nil)
	if err != nil {
		return issueRef{}, err
	}
	var issue searchIssue
	if err := json.Unmarshal(resp, &issue); err != nil {
		return issueRef{}, fmt.Errorf("parse Jira issue %s: %w", issueKey, err)
	}
	return issue.ref(), nil
}

func (c *Client) findErrorIssueTool(mgr *mcpClient.MCPManager) llms.Tool {
	tool := llms.Tool{
		Type: "function",
		Function: &llms.FunctionDefinition{
			Name: "jira_find_error_issue",
			Description: "Look up the open Jira issues for one error group. Computes the normalized issue key " +
				"(origin, method, status, normalized path) and the error signature, and returns the issues that match " +
				"the key and the issues that match the signature, plus the next step to take. " +
				"Always call this before recording an occurrence or creating an issue.",
			Parameters: map[string]any{
				"type":       "object",
				"properties": errorKeyProperties(),
				"required":   errorKeyRequired,
			},
		},
	}

	mgr.RegisterNativeTool(tool, func(ctx context.Context, argsJSON string) (string, error) {
		var in ErrorKeyInput
		if err := json.Unmarshal([]byte(argsJSON), &in); err != nil {
			return "", fmt.Errorf("parse jira_find_error_issue arguments: %w", err)
		}
		k, err := BuildErrorKey(in)
		if err != nil {
			return "", err
		}
		m, err := c.findErrorIssues(ctx, k)
		if err != nil {
			return "", err
		}

		next := "No open issue matches. Create one with jira_create_error_issue."
		if r, matchedBy, ok := m.target(); ok {
			next = fmt.Sprintf("Record this occurrence on %s (matched by %s) with jira_record_error_occurrence, "+
				"unless its comments already cover it.", r.Key, matchedBy)
			if r.Triaged {
				next = fmt.Sprintf("%s matches (by %s) but is triaged: do not comment on or modify it.", r.Key, matchedBy)
			}
		}
		return marshalResult(map[string]any{
			"error_key":         k,
			"key_matches":       nonNil(m.KeyMatches),
			"signature_matches": nonNil(m.SignatureMatches),
			"next_step":         next,
		})
	})
	return tool
}

func (c *Client) recordErrorOccurrenceTool(mgr *mcpClient.MCPManager) llms.Tool {
	props := errorKeyProperties()
	props["issue_key"] = map[string]any{
		"type":        "string",
		"description": "The issue returned by jira_find_error_issue, e.g. PULP-1234.",
	}
	props["comment"] = map[string]any{
		"type": "string",
		"description": "Jira wiki markup comment recording the occurrence: time range, count, one sample trace " +
			"and correlation id, and any new evidence. The error key line is added automatically.",
	}
	props["visibility_group"] = map[string]any{
		"type":        "string",
		"description": "Restrict the comment to this group (e.g. \"Red Hat Employee\") when it contains sensitive information. Optional.",
	}

	tool := llms.Tool{
		Type: "function",
		Function: &llms.FunctionDefinition{
			Name: "jira_record_error_occurrence",
			Description: "Record a new occurrence of an error group on an existing issue: adds a comment and adds the " +
				"error key and signature labels to the issue so later lookups find it. Refuses issues that do not match " +
				"the error key or signature, triaged issues, and closed issues.",
			Parameters: map[string]any{
				"type":       "object",
				"properties": props,
				"required":   append(slices.Clone(errorKeyRequired), "issue_key", "comment"),
			},
		},
	}

	mgr.RegisterNativeTool(tool, func(ctx context.Context, argsJSON string) (string, error) {
		var args struct {
			ErrorKeyInput
			IssueKey        string `json:"issue_key"`
			Comment         string `json:"comment"`
			VisibilityGroup string `json:"visibility_group"`
		}
		if err := json.Unmarshal([]byte(argsJSON), &args); err != nil {
			return "", fmt.Errorf("parse jira_record_error_occurrence arguments: %w", err)
		}
		k, err := BuildErrorKey(args.ErrorKeyInput)
		if err != nil {
			return "", err
		}
		r, err := c.getIssueRef(ctx, args.IssueKey)
		if err != nil {
			return "", err
		}

		switch {
		case r.project != c.project():
			return "", fmt.Errorf("%s is not in project %s; only issues in %s can be updated", r.Key, c.project(), c.project())
		case !matchesKey(r, k) && !matchesSignature(r, k):
			return "", fmt.Errorf("%s matches neither the error key (%s, label %s) nor the error signature (label %q); "+
				"use jira_find_error_issue to get the right issue", r.Key, k.SummaryPrefix, k.KeyLabel, k.SignatureLabel)
		case r.Triaged:
			return marshalResult(map[string]any{"recorded": false, "issue": r.Key, "reason": "issue is triaged; not modified"})
		case r.statusCategory == "done":
			return marshalResult(map[string]any{"recorded": false, "issue": r.Key,
				"reason": "issue is closed; call jira_find_error_issue again and create a new issue if nothing else matches"})
		}

		added, err := c.addMissingLabels(ctx, r, k)
		if err != nil {
			return "", err
		}

		body := map[string]any{"body": adfTextBlock(occurrenceHeader(k) + args.Comment)}
		if args.VisibilityGroup != "" {
			body["visibility"] = map[string]any{"type": "group", "identifier": args.VisibilityGroup}
		}
		if _, err := c.doRequest(ctx, http.MethodPost, "/rest/api/3/issue/"+url.PathEscape(r.Key)+"/comment", body); err != nil {
			return "", err
		}
		fmt.Fprintf(os.Stderr, "[jira] recorded occurrence of %s on %s\n", k.SummaryPrefix, r.Key)
		return marshalResult(map[string]any{"recorded": true, "issue": r.Key, "labels_added": nonNil(added)})
	})
	return tool
}

func (c *Client) addMissingLabels(ctx context.Context, r issueRef, k ErrorKey) ([]string, error) {
	var ops []map[string]any
	var added []string
	candidates := []string{k.KeyLabel}
	// Only give the issue this signature if it does not track another one yet: an issue
	// matched by path with a different error must not become the home of the new signature.
	if k.SignatureLabel != "" && !hasOtherSignature(r.Labels, k.SignatureLabel) {
		candidates = append(candidates, k.SignatureLabel)
	}
	for _, l := range candidates {
		if !slices.Contains(r.Labels, l) {
			ops = append(ops, map[string]any{"add": l})
			added = append(added, l)
		}
	}
	if len(ops) == 0 {
		return nil, nil
	}
	body := map[string]any{"update": map[string]any{"labels": ops}}
	if _, err := c.doRequest(ctx, http.MethodPut, "/rest/api/3/issue/"+url.PathEscape(r.Key), body); err != nil {
		return nil, fmt.Errorf("add labels to %s: %w", r.Key, err)
	}
	return added, nil
}

func hasOtherSignature(labels []string, sig string) bool {
	return slices.ContainsFunc(labels, func(l string) bool { return strings.HasPrefix(l, sigLabelPrefix) && l != sig })
}

func (c *Client) createErrorIssueTool(mgr *mcpClient.MCPManager) llms.Tool {
	props := errorKeyProperties()
	props["short_description"] = map[string]any{
		"type": "string",
		"description": "Short problem description for the summary, e.g. \"UnboundLocalError in content authentication\". " +
			"The \"[origin] [METHOD] [status] <normalized path>: \" prefix is added automatically.",
	}
	props["description"] = map[string]any{
		"type": "string",
		"description": "Jira wiki markup description: description, problem statement, per-hop trace evidence, " +
			"acceptance criteria, additional context. An \"Issue key\" section is prepended automatically; do not write one.",
	}
	props["priority"] = map[string]any{
		"type":        "string",
		"description": "Priority: Blocker, Critical, Major, Normal, Minor.",
	}
	props["issue_type"] = map[string]any{
		"type":        "string",
		"description": "Issue type. Default: Bug.",
	}
	props["additional_fields"] = map[string]any{
		"type":        "string",
		"description": "JSON string of additional fields, e.g. a security level for issues with sensitive information. Optional.",
	}

	tool := llms.Tool{
		Type: "function",
		Function: &llms.FunctionDefinition{
			Name: "jira_create_error_issue",
			Description: "Create a Jira issue for an error group. Builds the summary from the normalized issue key and " +
				"labels the issue with the error key and signature. Refuses to create the issue, and returns the existing " +
				"one, when an open issue already matches the error key or the error signature.",
			Parameters: map[string]any{
				"type":       "object",
				"properties": props,
				"required":   append(slices.Clone(errorKeyRequired), "short_description", "description"),
			},
		},
	}

	mgr.RegisterNativeTool(tool, func(ctx context.Context, argsJSON string) (string, error) {
		var args struct {
			ErrorKeyInput
			ShortDescription string `json:"short_description"`
			Description      string `json:"description"`
			Priority         string `json:"priority"`
			IssueType        string `json:"issue_type"`
			AdditionalFields string `json:"additional_fields"`
		}
		if err := json.Unmarshal([]byte(argsJSON), &args); err != nil {
			return "", fmt.Errorf("parse jira_create_error_issue arguments: %w", err)
		}
		k, err := BuildErrorKey(args.ErrorKeyInput)
		if err != nil {
			return "", err
		}
		m, err := c.findErrorIssues(ctx, k)
		if err != nil {
			return "", err
		}
		if r, matchedBy, ok := m.target(); ok {
			return marshalResult(map[string]any{
				"created":        false,
				"existing_issue": r,
				"matched_by":     matchedBy,
				"next_step":      "Record the occurrence on the existing issue with jira_record_error_occurrence (unless it is triaged).",
			})
		}

		issueType := args.IssueType
		if issueType == "" {
			issueType = defaultIssueType
		}
		labels := []string{agentLabel, k.KeyLabel}
		if k.SignatureLabel != "" {
			labels = append(labels, k.SignatureLabel)
		}
		fields := map[string]any{
			"project":     map[string]any{"key": c.project()},
			"issuetype":   map[string]any{"name": issueType},
			"summary":     buildSummary(k, args.ShortDescription),
			"description": adfTextBlock(issueKeySection(k) + args.Description),
			"labels":      labels,
		}
		if args.Priority != "" {
			fields["priority"] = map[string]any{"name": args.Priority}
		}
		if args.AdditionalFields != "" {
			var extra map[string]any
			if err := json.Unmarshal([]byte(args.AdditionalFields), &extra); err != nil {
				return "", fmt.Errorf("parse additional_fields: %w", err)
			}
			for name, v := range extra {
				if _, managed := fields[name]; !managed {
					fields[name] = v
				}
			}
		}

		resp, err := c.doRequest(ctx, http.MethodPost, "/rest/api/3/issue", map[string]any{"fields": fields})
		if err != nil {
			return "", err
		}
		var created struct {
			Key string `json:"key"`
		}
		if err := json.Unmarshal(resp, &created); err != nil || created.Key == "" {
			return "", fmt.Errorf("parse Jira create response: %s", string(resp))
		}
		c.rememberCreated(issueRef{Key: created.Key, Summary: fields["summary"].(string), Labels: labels, project: c.project()}, labels)
		fmt.Fprintf(os.Stderr, "[jira] created %s for %s\n", created.Key, k.SummaryPrefix)
		result := map[string]any{"created": true, "issue": created.Key, "summary": fields["summary"], "labels": labels}

		// Jira Cloud ignores components on create, so set the default component with an edit.
		// The issue exists either way: a failure here is reported, not returned as an error.
		componentBody := map[string]any{"fields": map[string]any{"components": []map[string]any{{"name": defaultComponent}}}}
		if _, err := c.doRequest(ctx, http.MethodPut, "/rest/api/3/issue/"+url.PathEscape(created.Key), componentBody); err != nil {
			fmt.Fprintf(os.Stderr, "[jira] could not set component %q on %s: %v\n", defaultComponent, created.Key, err)
			result["warning"] = fmt.Sprintf("issue created, but setting the %q component failed: %v", defaultComponent, err)
		}
		return marshalResult(result)
	})
	return tool
}

// isManagedLabel reports whether a label is maintained by the agent for deduplication.
func isManagedLabel(l string) bool {
	return l == agentLabel || strings.HasPrefix(l, keyLabelPrefix) || strings.HasPrefix(l, sigLabelPrefix)
}

// preserveManagedLabels returns the requested label list plus the managed labels the
// issue currently has, so a label edit cannot drop the agent's dedup labels.
func (c *Client) preserveManagedLabels(ctx context.Context, issueKey string, requested any) ([]string, error) {
	var labels []string
	switch v := requested.(type) {
	case []string:
		labels = slices.Clone(v)
	case []any:
		for _, l := range v {
			s, ok := l.(string)
			if !ok {
				return nil, fmt.Errorf("labels must be strings, got %T", l)
			}
			labels = append(labels, s)
		}
	case nil:
	default:
		return nil, fmt.Errorf("labels must be a list of strings, got %T", requested)
	}

	current, err := c.getIssueRef(ctx, issueKey)
	if err != nil {
		return nil, fmt.Errorf("read labels of %s: %w", issueKey, err)
	}
	for _, l := range current.Labels {
		if isManagedLabel(l) && !slices.Contains(labels, l) {
			labels = append(labels, l)
		}
	}
	return nonNil(labels), nil
}

func (c *Client) rememberCreated(r issueRef, labels []string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, l := range labels {
		c.created[l] = r
	}
}

func (c *Client) project() string {
	if c.Project != "" {
		return c.Project
	}
	return DefaultProject
}

func buildSummary(k ErrorKey, short string) string {
	s := k.SummaryPrefix
	if short = strings.TrimSpace(short); short != "" {
		s += ": " + short
	}
	if utf8.RuneCountInString(s) > maxSummaryLength {
		s = string([]rune(s)[:maxSummaryLength-3]) + "..."
	}
	return s
}

func issueKeySection(k ErrorKey) string {
	var b strings.Builder
	b.WriteString("h3. Issue key\n\n")
	fmt.Fprintf(&b, "* *Error origin:* {{%s}}\n", k.Origin)
	fmt.Fprintf(&b, "* *HTTP method:* %s\n", k.Method)
	fmt.Fprintf(&b, "* *HTTP status code:* %d\n", k.Status)
	fmt.Fprintf(&b, "* *Normalized path:* {{%s}}\n", k.NormalizedPath)
	if k.SignatureLabel != "" {
		fmt.Fprintf(&b, "* *Error signature:* {{%s: %s}}\n", k.ErrorType, k.NormalizedMessage)
	}
	labels := "{{" + k.KeyLabel + "}}"
	if k.SignatureLabel != "" {
		labels += ", {{" + k.SignatureLabel + "}}"
	}
	fmt.Fprintf(&b, "* *Dedup labels:* %s\n\n", labels)
	return b.String()
}

func occurrenceHeader(k ErrorKey) string {
	return fmt.Sprintf("*Occurrence:* {{%s}}\n\n", k.SummaryPrefix)
}

func jqlQuote(s string) string {
	return `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(s) + `"`
}

func containsKey(refs []issueRef, key string) bool {
	return slices.ContainsFunc(refs, func(r issueRef) bool { return r.Key == key })
}

func nonNil[T any](s []T) []T {
	if s == nil {
		return []T{}
	}
	return s
}

func marshalResult(v any) (string, error) {
	b, err := json.Marshal(v)
	if err != nil {
		return "", err
	}
	return string(b), nil
}
