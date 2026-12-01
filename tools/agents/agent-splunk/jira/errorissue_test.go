package jira

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	mcpClient "agent-splunk/mcp-client"
)

const unboundMsg = "cannot access local variable '_' where it is not associated with a value"

// fakeJira is a minimal Jira REST API: JQL search returns the configured issues
// (filtering is done by the client), and created issues are not searchable,
// like a Jira index that has not caught up yet.
type fakeJira struct {
	mu       sync.Mutex
	issues   []map[string]any
	created  []map[string]any
	comments map[string][]map[string]any
	labelOps map[string][]any
	edits    []map[string]any
	searches []string
	// endless makes every search page claim that more pages follow.
	endless bool
}

func newFakeJira(issues ...map[string]any) *fakeJira {
	return &fakeJira{issues: issues, comments: map[string][]map[string]any{}, labelOps: map[string][]any{}}
}

func fakeIssue(key, summary, statusCategory string, labels ...string) map[string]any {
	if labels == nil {
		labels = []string{}
	}
	return map[string]any{
		"key": key,
		"fields": map[string]any{
			"summary": summary,
			"labels":  labels,
			"created": "2026-11-29T03:08:12.596+0000",
			"project": map[string]any{"key": "PULP"},
			"status":  map[string]any{"name": "New", "statusCategory": map[string]any{"key": statusCategory}},
		},
	}
}

func (f *fakeJira) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	var body map[string]any
	if b, _ := io.ReadAll(r.Body); len(b) > 0 {
		_ = json.Unmarshal(b, &body)
	}
	path := r.URL.Path
	switch {
	case r.Method == http.MethodPost && path == "/rest/api/3/search/jql":
		f.searches = append(f.searches, body["jql"].(string))
		if f.endless {
			_ = json.NewEncoder(w).Encode(map[string]any{"issues": f.issues, "isLast": false, "nextPageToken": "more"})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"issues": f.issues, "isLast": true})
	case r.Method == http.MethodPost && path == "/rest/api/3/issue":
		f.created = append(f.created, body["fields"].(map[string]any))
		_ = json.NewEncoder(w).Encode(map[string]any{"key": "PULP-9000"})
	case r.Method == http.MethodGet && strings.HasPrefix(path, "/rest/api/3/issue/"):
		key := strings.TrimPrefix(path, "/rest/api/3/issue/")
		for _, i := range f.issues {
			if i["key"] == key {
				_ = json.NewEncoder(w).Encode(i)
				return
			}
		}
		http.Error(w, "not found", http.StatusNotFound)
	case r.Method == http.MethodPut && strings.HasPrefix(path, "/rest/api/3/issue/"):
		key := strings.TrimPrefix(path, "/rest/api/3/issue/")
		if update, ok := body["update"].(map[string]any); ok {
			f.labelOps[key] = append(f.labelOps[key], update["labels"].([]any)...)
		}
		if fields, ok := body["fields"].(map[string]any); ok {
			f.edits = append(f.edits, fields)
		}
		w.WriteHeader(http.StatusNoContent)
	case r.Method == http.MethodPost && strings.HasSuffix(path, "/comment"):
		key := strings.TrimSuffix(strings.TrimPrefix(path, "/rest/api/3/issue/"), "/comment")
		f.comments[key] = append(f.comments[key], body)
		_ = json.NewEncoder(w).Encode(map[string]any{"id": "1"})
	default:
		http.Error(w, "unexpected request "+r.Method+" "+path, http.StatusBadRequest)
	}
}

func setup(t *testing.T, f *fakeJira) *mcpClient.MCPManager {
	t.Helper()
	srv := httptest.NewServer(f)
	t.Cleanup(srv.Close)
	mgr := mcpClient.NewMCPManager()
	NewClient(srv.URL, "agent@example.com", "token").RegisterTools(mgr)
	return mgr
}

func call(t *testing.T, mgr *mcpClient.MCPManager, tool string, args map[string]any) (map[string]any, error) {
	t.Helper()
	b, _ := json.Marshal(args)
	out, err := mgr.CallTool(context.Background(), tool, string(b))
	if err != nil {
		return nil, err
	}
	var res map[string]any
	if jerr := json.Unmarshal([]byte(out), &res); jerr != nil {
		t.Fatalf("%s returned non-JSON output %q: %v", tool, out, jerr)
	}
	return res, nil
}

// basePathOf returns the distribution base path of a /api/pulp-content/public-copr/... test path.
func basePathOf(path string) string {
	return strings.Trim(strings.TrimPrefix(path, "/api/pulp-content/public-copr/"), "/")
}

func errorArgs(path string) map[string]any {
	return map[string]any{
		"origin": "pulp-content", "method": "GET", "status": 500, "path": path, "base_path": basePathOf(path),
		"error_type": "UnboundLocalError", "error_message": unboundMsg,
	}
}

func mustKey(t *testing.T, path string) ErrorKey {
	t.Helper()
	k, err := BuildErrorKey(ErrorKeyInput{
		Origin: "pulp-content", Method: "GET", Status: 500, Path: path, BasePath: basePathOf(path),
		ErrorType: "UnboundLocalError", ErrorMessage: unboundMsg,
	})
	if err != nil {
		t.Fatal(err)
	}
	return k
}

const (
	x86Path = "/api/pulp-content/public-copr/@copr/copr-dev/fedora-41-x86_64-devel/"
	ppcPath = "/api/pulp-content/public-copr/@copr/copr-dev/fedora-41-ppc64le-devel/"
)

func TestFindErrorIssueMatchesLegacySummaryAndSignature(t *testing.T) {
	legacy := fakeIssue("PULP-2809", "[pulp-content] [GET] [500] "+x86Path+": UnboundLocalError in aiohttp request handler", "new")
	sig := fakeIssue("PULP-2717", "[pulp-content] [GET] [500] /api/pulp-content/public-copr/mozixun/CachyOS/: UnboundLocalError", "new",
		mustKey(t, x86Path).SignatureLabel)
	unrelated := fakeIssue("PULP-2700", "[pulp-content] [GET] [500] "+x86Path+"repodata/: other", "new")
	f := newFakeJira(sig, legacy, unrelated)
	mgr := setup(t, f)

	res, err := call(t, mgr, "jira_find_error_issue", errorArgs(x86Path))
	if err != nil {
		t.Fatal(err)
	}
	if got := keys(res["key_matches"]); len(got) != 1 || got[0] != "PULP-2809" {
		t.Errorf("key_matches = %v, want [PULP-2809]", got)
	}
	if got := keys(res["signature_matches"]); len(got) != 1 || got[0] != "PULP-2717" {
		t.Errorf("signature_matches = %v, want [PULP-2717]", got)
	}
	if !strings.Contains(res["next_step"].(string), "PULP-2809") {
		t.Errorf("next_step should point at the key match: %v", res["next_step"])
	}
	jql := f.searches[0]
	for _, want := range []string{`project = "PULP"`, "statusCategory != Done", "reporter = currentUser()",
		mustKey(t, x86Path).KeyLabel, mustKey(t, x86Path).SignatureLabel} {
		if !strings.Contains(jql, want) {
			t.Errorf("JQL %q does not contain %q", jql, want)
		}
	}

	// A different chroot of the same bug only matches by signature.
	res, err = call(t, mgr, "jira_find_error_issue", errorArgs(ppcPath))
	if err != nil {
		t.Fatal(err)
	}
	if got := keys(res["key_matches"]); len(got) != 0 {
		t.Errorf("key_matches = %v, want none", got)
	}
	if !strings.Contains(res["next_step"].(string), "PULP-2717") {
		t.Errorf("next_step should point at the signature match: %v", res["next_step"])
	}
}

func TestCreateErrorIssueRefusesExistingSignature(t *testing.T) {
	f := newFakeJira(fakeIssue("PULP-2717", "[pulp-content] [GET] [500] /x/: y", "new", mustKey(t, x86Path).SignatureLabel))
	mgr := setup(t, f)

	args := errorArgs(ppcPath)
	args["short_description"] = "UnboundLocalError"
	args["description"] = "h3. Description\nboom"
	res, err := call(t, mgr, "jira_create_error_issue", args)
	if err != nil {
		t.Fatal(err)
	}
	if res["created"] != false || res["matched_by"] != "signature" {
		t.Errorf("expected a refusal matched by signature, got %v", res)
	}
	if len(f.created) != 0 {
		t.Errorf("no issue should have been created, got %v", f.created)
	}
}

func TestCreateErrorIssueAndDedupWithinRun(t *testing.T) {
	f := newFakeJira()
	mgr := setup(t, f)

	args := errorArgs(x86Path)
	args["short_description"] = "UnboundLocalError in content authentication"
	args["description"] = "h3. Description\nboom"
	args["additional_fields"] = `{"summary": "ignored", "security": {"name": "Red Hat Employee"}}`
	res, err := call(t, mgr, "jira_create_error_issue", args)
	if err != nil {
		t.Fatal(err)
	}
	if res["created"] != true || res["issue"] != "PULP-9000" {
		t.Fatalf("expected the issue to be created, got %v", res)
	}
	fields := f.created[0]
	k := mustKey(t, x86Path)
	if fields["summary"] != k.SummaryPrefix+": UnboundLocalError in content authentication" {
		t.Errorf("summary = %v", fields["summary"])
	}
	labels := fields["labels"].([]any)
	if len(labels) != 3 || labels[0] != agentLabel || labels[1] != k.KeyLabel || labels[2] != k.SignatureLabel {
		t.Errorf("labels = %v, want [%s %s %s]", labels, agentLabel, k.KeyLabel, k.SignatureLabel)
	}
	if fields["security"] == nil {
		t.Error("additional_fields were not merged")
	}
	if len(f.edits) != 1 {
		t.Fatalf("expected one follow-up edit setting the component, got %v", f.edits)
	}
	if comps, _ := json.Marshal(f.edits[0]["components"]); string(comps) != `[{"name":"services"}]` {
		t.Errorf("component edit = %s, want services", comps)
	}
	desc, _ := json.Marshal(fields["description"])
	for _, want := range []string{"Issue key", k.NormalizedPath, k.KeyLabel, "boom"} {
		if !strings.Contains(string(desc), want) {
			t.Errorf("description does not contain %q: %s", want, desc)
		}
	}

	// Same run, another chroot of the same bug: the new issue is not searchable yet
	// (the fake never returns created issues), but it must still be found.
	args = errorArgs(ppcPath)
	args["short_description"] = "UnboundLocalError"
	args["description"] = "x"
	res, err = call(t, mgr, "jira_create_error_issue", args)
	if err != nil {
		t.Fatal(err)
	}
	if res["created"] != false || res["matched_by"] != "signature" {
		t.Errorf("second create should be refused by signature, got %v", res)
	}
	if len(f.created) != 1 {
		t.Errorf("expected exactly one created issue, got %d", len(f.created))
	}
}

func TestRecordErrorOccurrence(t *testing.T) {
	k := mustKey(t, x86Path)
	f := newFakeJira(
		fakeIssue("PULP-2717", "[pulp-content] [GET] [500] /x/: y", "new", k.SignatureLabel),
		fakeIssue("PULP-2700", "[pulp-content] [GET] [504] "+x86Path+": timeout", "new"),
		fakeIssue("PULP-2701", "[pulp-content] [GET] [500] "+x86Path+": z", "new", triagedLabel),
		fakeIssue("PULP-2702", "[pulp-content] [GET] [500] "+x86Path+": z", "done"),
	)
	mgr := setup(t, f)

	args := errorArgs(ppcPath)
	args["issue_key"] = "PULP-2717"
	args["comment"] = "2 x GET 500 at 17:00 UTC"
	args["visibility_group"] = "Red Hat Employee"
	res, err := call(t, mgr, "jira_record_error_occurrence", args)
	if err != nil {
		t.Fatal(err)
	}
	if res["recorded"] != true {
		t.Fatalf("expected the occurrence to be recorded, got %v", res)
	}
	ppcKey := mustKey(t, ppcPath).KeyLabel
	if ops := f.labelOps["PULP-2717"]; len(ops) != 1 || ops[0].(map[string]any)["add"] != ppcKey {
		t.Errorf("label ops = %v, want only the new key label %s", ops, ppcKey)
	}
	comment := f.comments["PULP-2717"][0]
	if b, _ := json.Marshal(comment["body"]); !strings.Contains(string(b), "fedora-41-ppc64le-devel") || !strings.Contains(string(b), "17:00 UTC") {
		t.Errorf("comment body lacks the occurrence header or text: %s", b)
	}
	if comment["visibility"].(map[string]any)["type"] != "group" {
		t.Errorf("visibility = %v", comment["visibility"])
	}

	// Different status code on the same path: neither key nor signature matches.
	args["issue_key"] = "PULP-2700"
	if _, err := call(t, mgr, "jira_record_error_occurrence", args); err == nil || !strings.Contains(err.Error(), "matches neither") {
		t.Errorf("expected a mismatch error, got %v", err)
	}

	args = errorArgs(x86Path)
	args["comment"] = "c"
	for issue, reason := range map[string]string{"PULP-2701": "triaged", "PULP-2702": "closed"} {
		args["issue_key"] = issue
		res, err := call(t, mgr, "jira_record_error_occurrence", args)
		if err != nil {
			t.Fatal(err)
		}
		if res["recorded"] != false || !strings.Contains(res["reason"].(string), reason) {
			t.Errorf("%s: expected refusal (%s), got %v", issue, reason, res)
		}
		if len(f.comments[issue]) != 0 {
			t.Errorf("%s must not be commented on", issue)
		}
	}
}

// Every issue the agent creates carries a label, even without an error signature.
func TestCreateErrorIssueWithoutSignatureIsLabeled(t *testing.T) {
	f := newFakeJira()
	mgr := setup(t, f)
	res, err := call(t, mgr, "jira_create_error_issue", map[string]any{
		"origin": "unknown", "method": "GET", "status": 500, "path": "/api/pulp/acme/api/v3/tasks/",
		"short_description": "untraced 500", "description": "x",
		"additional_fields": `{"labels": ["other"]}`,
	})
	if err != nil {
		t.Fatal(err)
	}
	if res["created"] != true {
		t.Fatalf("expected the issue to be created, got %v", res)
	}
	labels := f.created[0]["labels"].([]any)
	if len(labels) != 2 || labels[0] != agentLabel || !strings.HasPrefix(labels[1].(string), keyLabelPrefix) {
		t.Errorf("labels = %v, want [%s splunk-key-...] (additional_fields must not replace them)", labels, agentLabel)
	}
}

func TestEditIssueKeepsManagedLabels(t *testing.T) {
	k := mustKey(t, x86Path)
	f := newFakeJira(fakeIssue("PULP-2809", "s", "new", agentLabel, k.KeyLabel, k.SignatureLabel, "old"))
	mgr := setup(t, f)

	for _, args := range []map[string]any{
		{"issue_key": "PULP-2809", "labels": []string{"triaged"}},
		{"issue_key": "PULP-2809", "additional_fields": `{"labels": []}`},
	} {
		if _, err := mgr.CallTool(context.Background(), "jira_edit_issue", mustJSON(args)); err != nil {
			t.Fatal(err)
		}
	}
	want := [][]any{
		{"triaged", agentLabel, k.KeyLabel, k.SignatureLabel},
		{agentLabel, k.KeyLabel, k.SignatureLabel},
	}
	for i, edit := range f.edits {
		got, _ := json.Marshal(edit["labels"])
		exp, _ := json.Marshal(want[i])
		if string(got) != string(exp) {
			t.Errorf("edit %d labels = %s, want %s", i, got, exp)
		}
	}
	if len(f.edits) != 2 {
		t.Errorf("expected 2 edits, got %d", len(f.edits))
	}
}

func mustJSON(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

func TestRecordErrorOccurrenceGuards(t *testing.T) {
	k := mustKey(t, x86Path)
	other := fakeIssue("OTHER-1", "s", "new", k.KeyLabel)
	other["fields"].(map[string]any)["project"] = map[string]any{"key": "OTHER"}
	// Matched by path, but it already tracks a different error signature.
	keyed := fakeIssue("PULP-2809", "s", "new", k.KeyLabel, sigLabelPrefix+"000000000000")
	f := newFakeJira(other, keyed)
	mgr := setup(t, f)

	args := errorArgs(x86Path)
	args["comment"] = "c"
	args["issue_key"] = "OTHER-1"
	if _, err := call(t, mgr, "jira_record_error_occurrence", args); err == nil || !strings.Contains(err.Error(), "not in project PULP") {
		t.Errorf("expected a project error, got %v", err)
	}
	if len(f.comments["OTHER-1"]) != 0 || len(f.labelOps["OTHER-1"]) != 0 {
		t.Error("an issue in another project must not be modified")
	}

	args["issue_key"] = "PULP-2809"
	res, err := call(t, mgr, "jira_record_error_occurrence", args)
	if err != nil {
		t.Fatal(err)
	}
	if res["recorded"] != true {
		t.Fatalf("expected the occurrence to be recorded, got %v", res)
	}
	if ops := f.labelOps["PULP-2809"]; len(ops) != 0 {
		t.Errorf("no label should be added to an issue that tracks another signature, got %v", ops)
	}
}

func TestFindErrorIssueFailsOnTruncatedSearch(t *testing.T) {
	f := newFakeJira(fakeIssue("PULP-1", "s", "new"))
	f.endless = true
	mgr := setup(t, f)
	if _, err := call(t, mgr, "jira_find_error_issue", errorArgs(x86Path)); err == nil || !strings.Contains(err.Error(), "partial result") {
		t.Errorf("expected a truncated search error, got %v", err)
	}
	if len(f.searches) != maxSearchPages {
		t.Errorf("searched %d pages, want %d", len(f.searches), maxSearchPages)
	}
}

func TestSearchReturnsCompactIssues(t *testing.T) {
	issue := fakeIssue("PULP-1", "summary", "new", "a")
	issue["fields"].(map[string]any)["description"] = map[string]any{"type": "doc", "content": strings.Repeat("x", 5000)}
	mgr := setup(t, newFakeJira(issue))

	b, _ := json.Marshal(map[string]any{"jql": "project = PULP"})
	out, err := mgr.CallTool(context.Background(), "jira_search", string(b))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out, "xxxx") || !strings.Contains(out, `"key":"PULP-1"`) || !strings.Contains(out, `"status":"New"`) {
		t.Errorf("unexpected compact search output: %s", out)
	}
}

func keys(v any) []string {
	var out []string
	for _, i := range v.([]any) {
		out = append(out, i.(map[string]any)["key"].(string))
	}
	return out
}
