package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRecordsToJSONFeedsHTMLReport(t *testing.T) {
	report := recordsToReport([]map[string]string{
		{"reqhost": "packages.redhat.com", "base_path": "api/pypi/public-rhai", "path_type": "PyPI", "_count": "1200"},
		{"reqhost": "console.redhat.com", "base_path": "api/pulp-content/foo", "path_type": "Content", "_count": "34"},
	})
	results, err := report.JSON()
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{`"reqHost": "packages.redhat.com"`, `"base_path": "api/pypi/public-rhai"`, `"count": "1200"`} {
		if !strings.Contains(results, want) {
			t.Errorf("missing %s in:\n%s", want, results)
		}
	}

	dir := t.TempDir()
	htmlPath, err := generateHTMLReport(dir, results)
	if err != nil {
		t.Fatal(err)
	}
	html, err := os.ReadFile(filepath.Clean(htmlPath))
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"packages.redhat.com", "api/pulp-content/foo", "1,234"} {
		if !strings.Contains(string(html), want) {
			t.Errorf("HTML report missing %q", want)
		}
	}
}

func TestTrafficQueryExcludesConsoleNoise(t *testing.T) {
	// 301 responses on console.redhat.com come from requests redirected through
	// another proxy, and 4xx responses are client errors from the same proxy
	// path, so neither must contribute to the report. The query is remote SPL
	// with no local evaluator, so the filter is verified stage by stage: exactly
	// one stage may mention statuscode and it must be this negation in full,
	// which also rejects a bypass such as "or true".
	const want = `| where !(reqhost matches "*console*redhat.com" and (num(statuscode) = 301 or (num(statuscode) >= 400 and num(statuscode) < 500)))`
	found := 0
	for i, stage := range strings.Split(trafficQuery, "\n") {
		if !strings.Contains(stage, "statuscode") {
			continue
		}
		found++
		if stage != want {
			t.Errorf("unexpected statuscode stage at line %d: %s", i+1, stage)
		}
	}
	if found != 1 {
		t.Fatalf("want exactly one statuscode filter stage, found %d:\n%s", found, trafficQuery)
	}
}

func TestPromptDataTruncatesButKeepsTotals(t *testing.T) {
	rows := make([]map[string]string, trafficPromptRows+5)
	for i := range rows {
		rows[i] = map[string]string{"reqhost": "packages.redhat.com", "base_path": fmt.Sprintf("api/pypi/p%d", i), "_count": "10"}
	}
	data, err := recordsToReport(rows).promptData()
	if err != nil {
		t.Fatal(err)
	}
	want := fmt.Sprintf("Total requests: %d across %d groups (top %d groups below)", 10*len(rows), len(rows), trafficPromptRows)
	if !strings.HasPrefix(data, want) {
		t.Errorf("unexpected header: %s", strings.SplitN(data, "\n", 2)[0])
	}
	if strings.Contains(data, fmt.Sprintf("p%d\"", trafficPromptRows)) {
		t.Error("rows beyond the prompt limit were included")
	}
}
