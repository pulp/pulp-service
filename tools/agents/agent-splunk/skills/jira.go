package skills

import (
	"fmt"
	"os"
)

// OpenJiraIssue returns a formated prompt that will create a new issue based on
// "result" (the outputs from another prompt interaction).
// The model extracts the raw attributes of every error group; whether an issue
// already exists is decided in Go by the jira_find_error_issue,
// jira_record_error_occurrence and jira_create_error_issue tools (see jira/errorkey.go):
// issues are matched by a deterministic issue key label (origin, method, status,
// normalized path) or by an error signature label (origin, error type, normalized
// message), so one code bug that surfaces on many paths is tracked as one issue.
func OpenJiraIssue(result, question string) string {
	fmt.Fprintf(os.Stderr, "\n[jira] checking for existing issues before creating a new one...\n")
	return fmt.Sprintf(
		"Based on the following analysis, you need to create a Jira issue or record an occurrence on an existing one — but first check the preconditions.\n\n"+
			"Step 0: Check the analysis for Akamai log (Sumo Logic) failures.\n"+
			"  If the analysis indicates that the Akamai logs could not be retrieved from Sumo Logic or that Sumo Logic was inaccessible\n"+
			"  (e.g. connection errors, authentication failures, timeouts, query errors, or any indication that log data is missing\n"+
			"  due to Sumo Logic unavailability), do NOT create or update any Jira issue.\n"+
			"  Instead, report that the analysis is incomplete due to Sumo Logic access failure and stop.\n\n"+
			"Step 1: Extract the attributes of every error group in the analysis.\n"+
			"  a) origin: the hop that emitted the error, as determined by the request trace in the analysis:\n"+
			"     pulp-api, pulp-content, nsgw, akamai-edge, or unknown. pulp-worker is never an origin; if the analysis lists it\n"+
			"     as a contributing cause, mention it in the issue but use the error origin.\n"+
			"     If the analysis reports the origin as unknown (trace unavailable), the origin is \"unknown\". Do NOT substitute\n"+
			"     the Pulp service the endpoint routes to; mention the routed service in the description instead.\n"+
			"  b) method: the HTTP method.\n"+
			"  c) status: the exact HTTP status code (500, 502, 503, 504, ...), never a class like 5xx.\n"+
			"  d) path: the request path of a sample request, exactly as logged. Do NOT normalize it or invent placeholders:\n"+
			"     the tools normalize it (ids, UUIDs and digests become placeholders; content file paths become <file>).\n"+
			"  e) base_path: for /api/pulp-content/<domain>/... paths, the distribution base path that follows the domain\n"+
			"     (e.g. for /api/pulp-content/public-copr/@copr/copr-dev/fedora-41-x86_64-devel/repodata/repomd.xml the\n"+
			"     base_path is @copr/copr-dev/fedora-41-x86_64-devel). Required for every content path, including a directory\n"+
			"     listing of the distribution itself.\n"+
			"  f) error_type and error_message: the error signature from the analysis, if there is one.\n"+
			"     For pulp-api and pulp-content errors: the exception class and its message from the traceback\n"+
			"     (e.g. error_type \"UnboundLocalError\", error_message \"cannot access local variable '_' where it is not associated with a value\").\n"+
			"     For nsgw errors: error_type \"envoy:<response flags>\" and error_message the Envoy response details\n"+
			"     (e.g. \"envoy:UH\" and \"no_healthy_upstream\").\n"+
			"     Only pass a signature that the analysis shows verbatim for this error group. If the traceback was truncated\n"+
			"     before the exception line, omit both fields and say in the issue that the signature is unknown.\n"+
			"     Never copy a signature from another error group or from a related issue.\n\n"+
			"  The issue key is (origin, method, status, normalized path). Errors with the same key are the same issue.\n"+
			"  The error signature groups one code bug that surfaces on many paths: an occurrence on a new path is recorded\n"+
			"  on the open issue that already has the same signature instead of opening a new issue per path.\n\n"+
			"Step 2: For each error group, call jira_find_error_issue with the attributes from Step 1.\n"+
			"  It returns the normalized error key, the open issues matching the key (key_matches), the open issues\n"+
			"  matching the error signature (signature_matches), and the next step. Follow the next step:\n"+
			"  - If an issue matches (a key match wins over a signature match):\n"+
			"    a) If it is triaged, do NOT comment on or modify it. Report the issue key and note that it is triaged.\n"+
			"    b) Otherwise use jira_get_comments to check whether the issue description or an existing comment already\n"+
			"       covers this occurrence (same time window, same sample requests or correlation ids, same evidence).\n"+
			"       If it is covered, do NOT add a duplicate; report the existing issue key.\n"+
			"    c) If it is not covered, call jira_record_error_occurrence with the same attributes, the issue key, and a\n"+
			"       short comment: time range, count, one sample trace and correlation id, and any new evidence. When the\n"+
			"       issue matched by signature, say that this is the same error on another path.\n"+
			"  - If nothing matches, call jira_create_error_issue with the same attributes, a short_description (the\n"+
			"    summary prefix \"[origin] [METHOD] [status] <normalized path>: \" is added for you), and a description.\n"+
			"    The \"Issue key\" section is added for you; the description holds the confidence and the per-hop trace evidence\n"+
			"    (Akamai, NSGW, and Pulp log lines with timestamps, Envoy flags/details, correlation id, and the Pulp error or\n"+
			"    traceback), then the problem statement and acceptance criteria. Do not list other Jira issues that merely\n"+
			"    share the error class; the signature label already groups the issues of one bug.\n"+
			"    If jira_create_error_issue answers created=false, it found an existing issue: handle it as a match (above).\n"+
			"  Create ONE issue per error group; never fold several error groups into one issue.\n"+
			"  Do not use jira_search or jira_add_comment to find or update error issues; the tools above do the matching.\n\n"+
			"Step 3: Sensitive information check.\n"+
			"  Before creating an issue or recording an occurrence, inspect the content for sensitive information such as:\n"+
			"  IP addresses, hostnames, internal URLs, credentials, tokens, API keys, usernames, or any infrastructure-specific details.\n"+
			"  If ANY sensitive information is present, the comment MUST be restricted with visibility_group \"Red Hat Employee\", and\n"+
			"  a new issue MUST be created with a security level visible only to Red Hat employees (pass it in additional_fields).\n\n"+
			"--- Analysis ---\n%s\n--- End of Analysis ---\n\n"+
			"Original user question: %s",
		result, question,
	)
}
