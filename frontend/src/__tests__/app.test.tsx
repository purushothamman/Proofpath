import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function makeFetchMock(
  routes: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    return routes(url, init);
  });
}

async function loginAs(email: string) {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "DemoPassw0rd!2026" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe("ProofPath React UI", () => {
  it("routes by GET /v1/me role, keeps storage empty, and clears session on 401 and logout", async () => {
    let return401 = false;
    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "jwt-in-memory",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u1", tenant_id: "t1", role: "student", full_name: "Asha Rao" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u1",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "student",
          full_name: "Asha Rao",
          email: "asha@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url === "/v1/submissions" && return401) {
        return jsonResponse(
          { error: { code: "AUTH_TOKEN_INVALID", message: "Expired", request_id: "r1", details: {} } },
          401,
        );
      }
      if (url.startsWith("/v1/jobs")) {
        if (return401) {
          return jsonResponse(
            { error: { code: "AUTH_TOKEN_INVALID", message: "Expired", request_id: "r1", details: {} } },
            401,
          );
        }
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (url.startsWith("/v1/credentials")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("asha@demo-a.edu.in");

    await screen.findByText("Upload Credential");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);

    // Logout returns to login
    fireEvent.click(screen.getByRole("button", { name: "Logout" }));
    await screen.findByText("ProofPath Sign In");

    // Re-login then trigger 401 -> automatically clears JWT and returns to login
    await loginAs("asha@demo-a.edu.in");
    await screen.findByText("Upload Credential");

    return401 = true;
    const file = new File(["%PDF-1.4"], "cert.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Credential file"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "Submit for Verification" }));

    await screen.findByText("ProofPath Sign In");
  });

  it("uploads credential, polls every 3s while non-terminal, and stops when all jobs are terminal", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let jobCalls = 0;

    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-stu",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u1", tenant_id: "t1", role: "student", full_name: "Asha Rao" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u1",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "student",
          full_name: "Asha Rao",
          email: "asha@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url === "/v1/submissions") {
        return jsonResponse(
          {
            job_id: "job-1",
            status: "QUEUED",
            status_url: "/v1/jobs/job-1",
            sha256: "a".repeat(64),
            created_at: "2026-12-15T10:00:00Z",
          },
          202,
        );
      }
      if (url.startsWith("/v1/jobs")) {
        jobCalls += 1;
        const status = jobCalls <= 2 ? "QUEUED" : "COMPLETED";
        return jsonResponse({
          items: [
            {
              job_id: "job-1",
              status,
              submitted_by: { user_id: "u1", full_name: null, roll_number: null },
              original_filename: "cert.pdf",
              document_type_hint: "INTERNSHIP_CERTIFICATE",
              verification_level: status === "COMPLETED" ? "AUTO_VERIFIED" : null,
              error_code: null,
              error_retryable: null,
              attempt_count: 1,
              replay_count: 0,
              created_at: "2026-12-15T10:00:00Z",
              terminal_at: status === "COMPLETED" ? "2026-12-15T10:00:05Z" : null,
            },
          ],
          next_cursor: null,
        });
      }
      if (url.startsWith("/v1/credentials")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("asha@demo-a.edu.in");
    await screen.findByText("Polling every 3s…");
    expect(jobCalls).toBe(1);

    // Advance 3s -> still QUEUED (call 2)
    await vi.advanceTimersByTimeAsync(3000);
    expect(jobCalls).toBe(2);

    // Advance 3s -> transitions to COMPLETED (call 3)
    await vi.advanceTimersByTimeAsync(3000);
    await screen.findByText("All jobs terminal");
    expect(jobCalls).toBe(3);

    // Advance another 6s -> polling has stopped
    await vi.advanceTimersByTimeAsync(6000);
    expect(jobCalls).toBe(3);
  });

  it("renders Officer Console shortlists, heatmap, fairness suppression, and NAAC CSV", async () => {
    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-off",
          token_type: "bearer",
          expires_in: 3600,
          user: {
            user_id: "u2",
            tenant_id: "t1",
            role: "placement_officer",
            full_name: "Rohan",
          },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u2",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "placement_officer",
          full_name: "Rohan",
          email: "officer@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.startsWith("/v1/analytics/shortlists")) {
        return jsonResponse({
          data_freshness: "2026-12-15T10:00:00Z",
          resolved_skills: ["python"],
          uncurated_skills: [],
          total: 1,
          items: [
            {
              student_id: "s1",
              roll_number: "21CSE042",
              full_name: "Asha Rao",
              department: "CSE",
              program: "BTECH",
              graduation_year: 2027,
              matched_skills: [
                {
                  skill: "python",
                  evidence_count: 2,
                  max_confidence: 0.95,
                  latest_evidence_date: "2026-07-31",
                  evidence_job_ids: ["job-1"],
                },
              ],
              student_verified_skill_count: 5,
              student_verified_credential_count: 3,
              shortlist_eligible: true,
            },
          ],
        });
      }
      if (url.startsWith("/v1/analytics/skill-gap")) {
        return jsonResponse({
          data_freshness: "2026-12-15T10:00:00Z",
          total: 1,
          cells: [
            {
              department: "CSE",
              graduation_year: 2027,
              canonical_skill: "docker",
              skill_category: "DEVOPS",
              cohort_size: 20,
              students_with_skill: 4,
              coverage_ratio: 0.2,
              demand_weight: 0.8,
              gap_score: 0.64,
              gap_band: "CRITICAL",
            },
          ],
        });
      }
      if (url.startsWith("/v1/analytics/fairness")) {
        return jsonResponse({
          data_freshness: "2026-12-15T10:00:00Z",
          min_group_size: 5,
          dir_threshold: 0.8,
          rows: [
            {
              graduation_year: 2027,
              audit_dimension: "GENDER",
              metric_name: "SHORTLIST_ELIGIBILITY_RATE",
              group_value: "FEMALE",
              group_student_count: 3,
              numerator: null,
              denominator: null,
              rate: null,
              reference_group_value: "MALE",
              reference_rate: 0.8,
              disparate_impact_ratio: null,
              parity_flag: "INSUFFICIENT_DATA",
              is_suppressed: true,
            },
          ],
        });
      }
      if (url.includes("format=csv")) {
        return new Response("# generated_at=2026-12-15T10:00:00Z\ndepartment,metric_code\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv",
            "Content-Disposition": 'attachment; filename="proofpath_naac_nirf_demo_2026-27.csv"',
          },
        });
      }
      if (url.startsWith("/v1/analytics/naac-nirf-summary")) {
        return jsonResponse({
          data_freshness: "2026-12-15T10:00:00Z",
          tenant_name: "Demo College A",
          aishe_code: "C-10001",
          academic_year: "2026-27",
          rows: [
            {
              department: "ALL",
              metric_code: "ENROLLED_STUDENTS",
              metric_label: "Enrolled Students",
              naac_reference: "Context",
              nirf_reference: null,
              unit: "COUNT",
              numerator: 120,
              denominator: null,
              metric_value: 120,
              evidence_job_count: 0,
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:mock"),
      revokeObjectURL: vi.fn(),
    });

    render(<App />);
    await loginAs("officer@demo-a.edu.in");

    await screen.findByRole("button", { name: "Search Shortlists" });
    fireEvent.click(screen.getByRole("button", { name: "Search Shortlists" }));
    await screen.findByText(/Machine-verified/);

    fireEvent.click(screen.getByRole("button", { name: "Skill-Gap Heatmap" }));
    await screen.findByText("CRITICAL");

    fireEvent.click(screen.getByRole("button", { name: "Fairness Audit" }));
    await screen.findByText("Suppressed");

    fireEvent.click(screen.getByRole("button", { name: "NAAC / NIRF" }));
    await screen.findByText("Enrolled Students");
    fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining("format=csv"),
        expect.any(Object),
      ),
    );
  });

  it("renders Admin Console DLQ sorted with retryable first and triggers replay & policy update", async () => {
    const fetchMock = makeFetchMock((url, init) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-adm",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u3", tenant_id: "t1", role: "admin", full_name: "Meera" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u3",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "admin",
          full_name: "Meera",
          email: "admin@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.startsWith("/v1/jobs?") && url.includes("DEAD_LETTER")) {
        return jsonResponse({
          items: [
            {
              job_id: "j-perm",
              status: "DEAD_LETTER",
              submitted_by: { user_id: "s1", full_name: "Asha", roll_number: "R1" },
              original_filename: "corrupt.pdf",
              document_type_hint: null,
              verification_level: null,
              error_code: "PDF_CORRUPT",
              error_retryable: false,
              attempt_count: 1,
              replay_count: 0,
              created_at: "2026-12-15T10:00:00Z",
              terminal_at: "2026-12-15T10:00:02Z",
            },
            {
              job_id: "j-retry",
              status: "DEAD_LETTER",
              submitted_by: { user_id: "s1", full_name: "Asha", roll_number: "R1" },
              original_filename: "rate_limited.pdf",
              document_type_hint: null,
              verification_level: null,
              error_code: "LLM_RATE_LIMITED",
              error_retryable: true,
              attempt_count: 5,
              replay_count: 0,
              created_at: "2026-12-15T10:00:00Z",
              terminal_at: "2026-12-15T10:00:10Z",
            },
          ],
          next_cursor: null,
        });
      }
      if (url === "/v1/jobs/j-retry/replay") {
        return jsonResponse({ job_id: "j-retry", status: "QUEUED", replay_count: 1, status_url: "/v1/jobs/j-retry" }, 202);
      }
      if (url === "/v1/admin/policy" && init?.method === "PUT") {
        return jsonResponse({ effective: JSON.parse(String(init.body)), overrides: {}, platform_caps: {} });
      }
      if (url === "/v1/admin/policy") {
        return jsonResponse({
          effective: {
            max_file_size_bytes: 10485760,
            allowed_mime_types: ["application/pdf", "image/png", "image/jpeg"],
            max_pdf_pages: 15,
            daily_upload_limit_per_student: 50,
            auto_verify_min_confidence: 0.8,
            signed_url_ttl_seconds: 300,
            max_replays_per_job: 3,
          },
          overrides: {},
          platform_caps: { max_file_size_bytes: 20971520 },
        });
      }
      if (url.startsWith("/v1/admin/audit-logs")) {
        return jsonResponse({
          items: [
            {
              audit_id: 1,
              occurred_at: "2026-12-15T10:05:00Z",
              actor_user_id: "u3",
              actor_role: "admin",
              action: "JOB_REPLAY_REQUESTED",
              resource_type: "job",
              resource_id: "j-retry",
              job_id: "j-retry",
              request_id: "req-1",
              ip_address: null,
              details: {},
            },
          ],
          next_cursor: null,
        });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("admin@demo-a.edu.in");

    await screen.findByText("rate_limited.pdf");
    const rows = screen.getAllByRole("row");
    // Header + 2 rows; retryable row (rate_limited.pdf) must appear before non-retryable (corrupt.pdf)
    expect(rows[1]).toHaveTextContent("rate_limited.pdf");
    expect(rows[2]).toHaveTextContent("corrupt.pdf");

    fireEvent.change(screen.getByLabelText(/Replay Audit Reason/), {
      target: { value: "Gemini 429 resolved" },
    });
    fireEvent.click(screen.getAllByRole("button", { name: "Replay" })[0]);
    await screen.findByText(/Replayed j-retry/);

    fireEvent.click(screen.getByRole("button", { name: "Policy" }));
    await screen.findByRole("button", { name: "Save Policy" });
    fireEvent.click(screen.getByRole("button", { name: "Save Policy" }));
    await screen.findByText("Tenant policy updated.");

    fireEvent.click(screen.getByRole("button", { name: "Audit Logs" }));
    await screen.findByText("JOB_REPLAY_REQUESTED");
  });

  it("separates student uploads into 3 buckets, shows rejection notice, and displays admin manual review risk flags", async () => {
    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-stu",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u1", tenant_id: "t1", role: "student", full_name: "Asha Rao" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u1",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "student",
          full_name: "Asha Rao",
          email: "asha@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.startsWith("/v1/jobs")) {
        return jsonResponse({
          items: [
            {
              job_id: "j-rej",
              status: "REJECTED",
              submitted_by: { user_id: "u1", full_name: null, roll_number: null },
              original_filename: "aadhaar.pdf",
              document_type_hint: null,
              document_type: "OTHER",
              document_bucket: "REJECTED",
              risk_flags: [],
              shareable_with_recruiters: false,
              verification_level: null,
              error_code: "INVALID_DOCUMENT_TYPE",
              error_retryable: false,
              attempt_count: 1,
              replay_count: 0,
              created_at: "2026-12-31T10:00:00Z",
              terminal_at: "2026-12-31T10:00:02Z",
            },
          ],
          next_cursor: null,
        });
      }
      if (url.startsWith("/v1/credentials")) {
        return jsonResponse({
          items: [
            {
              job_id: "c-course",
              student: { user_id: "u1", full_name: null, roll_number: null },
              credential_type: "COURSE_CERTIFICATION",
              document_type: "COURSE_CERTIFICATE",
              document_bucket: "VERIFIED_CREDENTIAL",
              risk_flags: [],
              shareable_with_recruiters: true,
              title: "NPTEL Python Course",
              issuer_name: "NPTEL",
              issue_date: "2026-02-15",
              start_date: null,
              end_date: null,
              skills: [{ name: "Python", name_normalized: "python", confidence: 0.96 }],
              scores: [],
              verification_level: "AUTO_VERIFIED",
              holder_name_match: "MATCH",
              warnings: [],
              verified_at: "2026-12-31T10:00:05Z",
            },
            {
              job_id: "c-res",
              student: { user_id: "u1", full_name: null, roll_number: null },
              credential_type: "RESUME",
              document_type: "RESUME",
              document_bucket: "CAREER_PROFILE",
              risk_flags: [],
              shareable_with_recruiters: false,
              title: "Asha Rao CV",
              issuer_name: null,
              issue_date: null,
              start_date: null,
              end_date: null,
              skills: [{ name: "Rust", name_normalized: "rust", confidence: 0.85 }],
              scores: [],
              verification_level: "CLAIMED_ONLY",
              holder_name_match: "MATCH",
              warnings: [],
              verified_at: "2026-12-31T10:00:06Z",
            },
            {
              job_id: "c-off",
              student: { user_id: "u1", full_name: null, roll_number: null },
              credential_type: "OTHER",
              document_type: "INTERNSHIP_OFFER",
              document_bucket: "PLACEMENT_RECORD",
              risk_flags: [],
              shareable_with_recruiters: false,
              title: "Zoho SDE Offer",
              issuer_name: "Zoho Corp",
              issue_date: "2026-03-01",
              start_date: null,
              end_date: null,
              skills: [],
              scores: [],
              verification_level: "OFFER_RECORDED",
              holder_name_match: "MATCH",
              warnings: [],
              verified_at: "2026-12-31T10:00:07Z",
            },
          ],
          next_cursor: null,
        });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("asha@demo-a.edu.in");

    await screen.findByText("NPTEL Python Course");
    expect(screen.getByText(/deleted from storage/i)).toBeInTheDocument();
    expect(screen.getByText("Deleted")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Career Profile \(Resume\)/ }));
    await screen.findByText("Asha Rao CV");
    expect(screen.getByText("Claimed Only — Not Verified")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Placement Records \(Offers\)/ }));
    await screen.findByText("Zoho SDE Offer");
    expect(screen.getByText(/Private \(Not Shareable\)/)).toBeInTheDocument();
  });

  it("renders Admin Console Manual Review tab with highlighted risk flags", async () => {
    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-adm",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u3", tenant_id: "t1", role: "admin", full_name: "Meera" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u3",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "admin",
          full_name: "Meera",
          email: "admin@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.includes("verification_level=MANUAL_REVIEW")) {
        return jsonResponse({
          items: [
            {
              job_id: "j-int",
              status: "COMPLETED",
              submitted_by: { user_id: "s1", full_name: "Asha Rao", roll_number: "21CSE042" },
              original_filename: "intern_letter.pdf",
              document_type_hint: "INTERNSHIP_CERTIFICATE",
              document_type: "INTERNSHIP_COMPLETION",
              document_bucket: "VERIFIED_CREDENTIAL",
              risk_flags: ["PERSONAL_EMAIL_DOMAIN", "MISSING_DURATION_OR_DATES"],
              shareable_with_recruiters: false,
              verification_level: "MANUAL_REVIEW",
              error_code: null,
              error_retryable: null,
              attempt_count: 1,
              replay_count: 0,
              created_at: "2026-12-31T10:00:00Z",
              terminal_at: "2026-12-31T10:00:05Z",
            },
          ],
          next_cursor: null,
        });
      }
      if (url.startsWith("/v1/jobs")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("admin@demo-a.edu.in");

    await screen.findByRole("button", { name: "Manual Review" });
    fireEvent.click(screen.getByRole("button", { name: "Manual Review" }));
    await screen.findByText("INTERNSHIP_COMPLETION");
    expect(screen.getByText("PERSONAL_EMAIL_DOMAIN")).toBeInTheDocument();
    expect(screen.getByText("MISSING_DURATION_OR_DATES")).toBeInTheDocument();
  });

  it("runs Student AI skill test modal and shows Resume vs. Proof gap check & separate badges", async () => {
    const fetchMock = makeFetchMock((url, init) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-stu",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u1", tenant_id: "t1", role: "student", full_name: "Asha Rao" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u1",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "student",
          full_name: "Asha Rao",
          email: "asha@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.startsWith("/v1/jobs")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (url.startsWith("/v1/credentials")) {
        return jsonResponse({
          items: [
            {
              job_id: "c-course",
              student: { user_id: "u1", full_name: null, roll_number: null },
              credential_type: "COURSE_CERTIFICATION",
              document_type: "COURSE_CERTIFICATE",
              document_bucket: "VERIFIED_CREDENTIAL",
              risk_flags: [],
              shareable_with_recruiters: true,
              title: "NPTEL Python Course",
              issuer_name: "NPTEL",
              issue_date: "2026-02-15",
              start_date: null,
              end_date: null,
              skills: [{ name: "Python", name_normalized: "python", confidence: 0.96 }],
              scores: [],
              verification_level: "AUTO_VERIFIED",
              holder_name_match: "MATCH",
              warnings: [],
              verified_at: "2026-12-31T10:00:05Z",
            },
          ],
          next_cursor: null,
        });
      }
      if (url === "/v1/assessments" && init?.method === "POST") {
        return jsonResponse(
          {
            assessment_id: "a-1",
            job_id: "c-course",
            certificate_title: "NPTEL Python Course",
            certificate_verification_level: "AUTO_VERIFIED",
            status: "IN_PROGRESS",
            current_question_number: 1,
            total_questions: 5,
            next_question: {
              question_id: "q-1",
              question_number: 1,
              total_questions: 5,
              pool_role: "ADAPTIVE_MCQ",
              difficulty: "MEDIUM",
              skill_tag: "Python",
              prompt: "Which tool manages Python virtual environments?",
              code_snippet: null,
              options: ["venv", "chmod", "ls", "tar"],
              time_limit_seconds: 60,
            },
            overall_proficiency: null,
            skill_scores: [],
            weak_skills: [],
            tab_switch_count: 0,
            paste_count: 0,
            integrity_status: "CLEAN",
            started_at: "2026-12-31T10:00:00Z",
            completed_at: null,
            question_reviews: [],
          },
          201,
        );
      }
      if (url === "/v1/assessments/a-1/answer") {
        return jsonResponse({
          assessment_id: "a-1",
          job_id: "c-course",
          certificate_title: "NPTEL Python Course",
          certificate_verification_level: "AUTO_VERIFIED",
          status: "COMPLETED",
          current_question_number: 5,
          total_questions: 5,
          next_question: null,
          overall_proficiency: 80,
          skill_scores: [
            { skill: "Python", certificate_evidence: true, assessed_proficiency: 80, level: "STRONG" },
          ],
          weak_skills: [],
          tab_switch_count: 0,
          paste_count: 0,
          integrity_status: "CLEAN",
          started_at: "2026-12-31T10:00:00Z",
          completed_at: "2026-12-31T10:02:00Z",
          question_reviews: [],
        });
      }
      if (url === "/v1/assessments") {
        return jsonResponse({
          items: [
            {
              assessment_id: "a-0",
              job_id: "c-course",
              student: { user_id: "u1", full_name: null, roll_number: null },
              certificate_title: "NPTEL Python Course",
              certificate_verification_level: "AUTO_VERIFIED",
              status: "COMPLETED",
              overall_proficiency: 80,
              weak_skills: [],
              tab_switch_count: 0,
              paste_count: 0,
              integrity_status: "CLEAN",
              started_at: "2026-12-31T10:00:00Z",
              completed_at: "2026-12-31T10:02:00Z",
            },
          ],
        });
      }
      if (url === "/v1/students/me/skill-profile") {
        return jsonResponse({
          student_id: "u1",
          full_name: "Asha Rao",
          total_skills: 2,
          proven_count: 1,
          verified_unassessed_count: 0,
          needs_practice_count: 0,
          unverified_claim_count: 1,
          items: [
            {
              skill: "Python",
              name_normalized: "python",
              verdict: "PROVEN",
              certificate_verified: true,
              certificate_statuses: ["AUTO_VERIFIED"],
              assessed_proficiency: 80,
              assessment_level: "STRONG",
              claimed_on_resume: true,
            },
            {
              skill: "Kubernetes",
              name_normalized: "kubernetes",
              verdict: "UNVERIFIED_CLAIM",
              certificate_verified: false,
              certificate_statuses: [],
              assessed_proficiency: null,
              assessment_level: null,
              claimed_on_resume: true,
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("asha@demo-a.edu.in");

    await screen.findByText("Assessed: 80%");
    expect(screen.getByText("Resume vs. Proof Gap Check")).toBeInTheDocument();
    expect(screen.getByText("PROVEN")).toBeInTheDocument();
    expect(screen.getByText("UNVERIFIED_CLAIM")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Verify Skill (AI Test)" }));
    await screen.findByText("Which tool manages Python virtual environments?");
    fireEvent.click(screen.getByRole("button", { name: "venv" }));
    fireEvent.click(screen.getByRole("button", { name: "Submit Answer" }));
    await screen.findByText("Demonstrated Proficiency");
    expect(screen.getByText("80%")).toBeInTheDocument();
  });

  it("renders Admin Skill Readiness tab with assessed proficiency and integrity status", async () => {
    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-adm",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u3", tenant_id: "t1", role: "admin", full_name: "Meera" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u3",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "admin",
          full_name: "Meera",
          email: "admin@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url === "/v1/assessments/summary") {
        return jsonResponse({
          total_completed: 1,
          flagged_count: 1,
          avg_proficiency: 60,
          weak_skills: [{ skill: "SQL", student_count: 1, avg_proficiency: 40 }],
          recent_assessments: [
            {
              assessment_id: "a-1",
              job_id: "j-1",
              student: { user_id: "s1", full_name: "Asha Rao", roll_number: "21CSE042" },
              certificate_title: "NPTEL Python",
              certificate_verification_level: "AUTO_VERIFIED",
              status: "COMPLETED",
              overall_proficiency: 60,
              weak_skills: ["SQL"],
              tab_switch_count: 2,
              paste_count: 0,
              integrity_status: "FLAGGED",
              started_at: "2026-12-31T10:00:00Z",
              completed_at: "2026-12-31T10:02:00Z",
            },
          ],
        });
      }
      if (url.startsWith("/v1/jobs")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("admin@demo-a.edu.in");

    await screen.findByRole("button", { name: "Skill Readiness" });
    fireEvent.click(screen.getByRole("button", { name: "Skill Readiness" }));
    await screen.findByText("60%");
    expect(screen.getByText("FLAGGED")).toBeInTheDocument();
    expect(screen.getByText(/SQL: 40%/)).toBeInTheDocument();
  });

  it("manages recruiter share link in StudentPortal and renders public /verify/:token without login", async () => {
    const origPath = window.location.pathname;
    let activeLink: {
      share_token: string;
      is_active: boolean;
      include_resume_gap: boolean;
      view_count: number;
      created_at: string;
    } | null = null;

    const fetchMock = makeFetchMock((url, init) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-stu",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u1", tenant_id: "t1", role: "student", full_name: "Asha Rao" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u1",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "student",
          full_name: "Asha Rao",
          email: "asha@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url === "/v1/students/me/share-link" && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        activeLink = {
          share_token: body.rotate ? "tok_rotated_1234567890" : "tok_initial_1234567890",
          is_active: true,
          include_resume_gap: Boolean(body.include_resume_gap),
          view_count: 2,
          created_at: "2026-12-31T10:00:00Z",
        };
        return jsonResponse(activeLink);
      }
      if (url === "/v1/students/me/share-link" && init?.method === "DELETE") {
        activeLink = null;
        return new Response(null, { status: 204 });
      }
      if (url === "/v1/students/me/share-link") {
        return jsonResponse(activeLink);
      }
      if (url.startsWith("/v1/jobs") || url.startsWith("/v1/credentials")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (url === "/v1/public/verify/tok_public_valid_123456") {
        return jsonResponse({
          candidate_name: "Asha Rao",
          college_name: "Demo Institute A",
          verified_as_of: "2026-12-31T10:00:00Z",
          credentials: [
            {
              title: "NPTEL Python",
              document_type: "COURSE_CERTIFICATE",
              issuer_name: "NPTEL",
              issue_date: "2026-02-15",
              certificate_status: "AUTO_VERIFIED",
              skills: ["Python"],
              file_sha256: "a".repeat(64),
              assessed_proficiency: 85,
              assessment_integrity: "CLEAN",
            },
          ],
          resume_gap: [
            { skill: "Python", verdict: "PROVEN", assessed_proficiency: 85 },
          ],
        });
      }
      if (url === "/v1/public/verify/tok_public_revoked_123456") {
        return jsonResponse(
          { error: { code: "NOT_FOUND", message: "Revoked", request_id: "r1", details: {} } },
          404,
        );
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    // 1. Authenticated Student Portal share-link lifecycle
    render(<App />);
    await loginAs("asha@demo-a.edu.in");
    await screen.findByText("Recruiter Verification Link");
    fireEvent.click(screen.getByRole("button", { name: "Generate Verification Link" }));
    await screen.findByDisplayValue(/\/verify\/tok_initial_1234567890/);
    fireEvent.click(screen.getByRole("button", { name: "Revoke Link" }));
    await screen.findByRole("button", { name: "Generate Verification Link" });
    cleanup();

    // 2. Public unauthenticated /verify/:token (valid)
    window.history.pushState({}, "", "/verify/tok_public_valid_123456");
    render(<App />);
    await screen.findByText("Verified by ProofPath");
    expect(screen.getByText("Asha Rao")).toBeInTheDocument();
    expect(screen.getByText("Assessed: 85%")).toBeInTheDocument();
    expect(screen.getByText("PROVEN")).toBeInTheDocument();
    cleanup();

    // 3. Public unauthenticated /verify/:token (revoked 404)
    window.history.pushState({}, "", "/verify/tok_public_revoked_123456");
    render(<App />);
    await screen.findByText("Verification Link Unavailable");
    window.history.pushState({}, "", origPath);
  });

  it("approves and rejects manual review items from Admin Console and refreshes queue", async () => {
    let items = [
      {
        job_id: "j-int-1",
        status: "COMPLETED",
        submitted_by: { user_id: "s1", full_name: "Asha Rao", roll_number: "21CSE042" },
        original_filename: "intern_a.pdf",
        document_type_hint: "INTERNSHIP_CERTIFICATE",
        document_type: "INTERNSHIP_COMPLETION",
        document_bucket: "VERIFIED_CREDENTIAL",
        risk_flags: ["PERSONAL_EMAIL_DOMAIN"],
        shareable_with_recruiters: false,
        verification_level: "MANUAL_REVIEW",
        error_code: null,
        error_retryable: null,
        attempt_count: 1,
        replay_count: 0,
        created_at: "2026-12-31T10:00:00Z",
        terminal_at: "2026-12-31T10:00:05Z",
      },
      {
        job_id: "j-int-2",
        status: "COMPLETED",
        submitted_by: { user_id: "s2", full_name: "Rohan D", roll_number: "21CSE043" },
        original_filename: "intern_b.pdf",
        document_type_hint: "INTERNSHIP_CERTIFICATE",
        document_type: "INTERNSHIP_COMPLETION",
        document_bucket: "VERIFIED_CREDENTIAL",
        risk_flags: ["MISSING_SIGNATORY"],
        shareable_with_recruiters: false,
        verification_level: "MANUAL_REVIEW",
        error_code: null,
        error_retryable: null,
        attempt_count: 1,
        replay_count: 0,
        created_at: "2026-12-31T10:01:00Z",
        terminal_at: "2026-12-31T10:01:05Z",
      },
    ];
    const decisions: Array<{ url: string; body: unknown }> = [];
    vi.spyOn(window, "prompt").mockReturnValue("Invalid signatory");

    const fetchMock = makeFetchMock((url, init) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-adm",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u3", tenant_id: "t1", role: "admin", full_name: "Meera" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u3",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "admin",
          full_name: "Meera",
          email: "admin@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.endsWith("/review") && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        decisions.push({ url, body });
        const id = url.split("/")[4];
        items = items.filter((j) => j.job_id !== id);
        return jsonResponse({
          job_id: id,
          status: body.decision === "APPROVE" ? "COMPLETED" : "REJECTED",
          verification_level: body.decision === "APPROVE" ? "MANUALLY_VERIFIED" : null,
          shareable_with_recruiters: body.decision === "APPROVE",
          decision: body.decision,
          note: body.note ?? null,
        });
      }
      if (url.includes("verification_level=MANUAL_REVIEW")) {
        return jsonResponse({ items, next_cursor: null });
      }
      if (url.startsWith("/v1/jobs")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("admin@demo-a.edu.in");
    await screen.findByRole("button", { name: "Manual Review" });
    fireEvent.click(screen.getByRole("button", { name: "Manual Review" }));
    await screen.findByText("intern_a.pdf");

    fireEvent.click(screen.getAllByRole("button", { name: "Approve" })[0]);
    await screen.findByText(/MANUALLY_VERIFIED/);
    expect(screen.queryByText("intern_a.pdf")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await screen.findByText("No submissions awaiting manual review.");

    expect(decisions).toEqual([
      { url: "/v1/admin/jobs/j-int-1/review", body: { decision: "APPROVE", note: null } },
      {
        url: "/v1/admin/jobs/j-int-2/review",
        body: { decision: "REJECT", note: "Invalid signatory" },
      },
    ]);
  });

  it("opens StudentEvidenceModal from Officer Shortlists and lazily previews individual PDFs", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    const previewCalls: string[] = [];

    const fetchMock = makeFetchMock((url) => {
      if (url === "/v1/auth/token") {
        return jsonResponse({
          access_token: "tok-off",
          token_type: "bearer",
          expires_in: 3600,
          user: { user_id: "u2", tenant_id: "t1", role: "placement_officer", full_name: "Rohan" },
        });
      }
      if (url === "/v1/me") {
        return jsonResponse({
          user_id: "u2",
          tenant_id: "t1",
          tenant_slug: "demo-college-a",
          tenant_name: "Demo College A",
          role: "placement_officer",
          full_name: "Rohan",
          email: "officer@demo-a.edu.in",
          student_profile: null,
        });
      }
      if (url.startsWith("/v1/analytics/shortlists")) {
        return jsonResponse({
          data_freshness: "2026-12-31T10:00:00Z",
          resolved_skills: ["python", "sql"],
          uncurated_skills: [],
          total: 1,
          items: [
            {
              student_id: "s-asha",
              roll_number: "21CSE042",
              full_name: "Asha Rao",
              department: "CSE",
              program: "BTECH",
              graduation_year: 2027,
              matched_skills: [
                {
                  skill: "Python",
                  evidence_count: 2,
                  max_confidence: 0.95,
                  latest_evidence_date: "2026-07-31",
                  evidence_job_ids: ["j-1", "j-2"],
                },
              ],
              student_verified_skill_count: 4,
              student_verified_credential_count: 2,
              shortlist_eligible: true,
            },
          ],
        });
      }
      if (url.startsWith("/v1/analytics/students/s-asha/evidence")) {
        return jsonResponse({
          student_id: "s-asha",
          full_name: "Asha Rao",
          roll_number: "21CSE042",
          department: "CSE",
          graduation_year: 2027,
          total_verified_certificates: 2,
          searched_skills: ["python", "sql"],
          matched_certificates: [
            {
              job_id: "j-1",
              filename: "nptel_python.pdf",
              credential_title: "NPTEL Python & SQL",
              issuer: "NPTEL",
              document_type: "COURSE_CERTIFICATE",
              verification_level: "AUTO_VERIFIED",
              skills: ["Python", "SQL"],
              matched_skills: ["Python", "SQL"],
              created_at: "2026-12-20T10:00:00Z",
              file_sha256: "a".repeat(64),
              latest_assessment: {
                overall_proficiency: 88,
                integrity_status: "CLEAN",
                completed_at: "2026-12-21T10:00:00Z",
              },
            },
          ],
          other_certificates: [
            {
              job_id: "j-2",
              filename: "aws_ccp.pdf",
              credential_title: "AWS Cloud Practitioner",
              issuer: "AWS",
              document_type: "COURSE_CERTIFICATE",
              verification_level: "MANUALLY_VERIFIED",
              skills: ["AWS"],
              matched_skills: [],
              created_at: "2026-12-18T10:00:00Z",
              file_sha256: "b".repeat(64),
              latest_assessment: null,
            },
          ],
        });
      }
      if (url.startsWith("/v1/jobs/") && url.endsWith("/preview-url")) {
        previewCalls.push(url);
        return jsonResponse({ url: "http://127.0.0.1:8000/signed.pdf", expires_at: "2026-12-31T12:00:00Z" });
      }
      return jsonResponse({}, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await loginAs("officer@demo-a.edu.in");
    await screen.findByRole("button", { name: "Search Shortlists" });
    fireEvent.click(screen.getByRole("button", { name: "Search Shortlists" }));
    await screen.findByRole("button", { name: "View Proof" });
    fireEvent.click(screen.getByRole("button", { name: "View Proof" }));

    await screen.findByText("NPTEL Python & SQL");
    expect(screen.getByText("AWS Cloud Practitioner")).toBeInTheDocument();
    expect(screen.getByText("Assessed: 88%")).toBeInTheDocument();
    expect(screen.getByText("MANUALLY_VERIFIED")).toBeInTheDocument();
    expect(previewCalls).toHaveLength(0);

    fireEvent.click(screen.getAllByRole("button", { name: "Preview PDF" })[1]);
    await waitFor(() => expect(previewCalls).toEqual(["/v1/jobs/j-2/preview-url"]));
    expect(openSpy).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/signed.pdf",
      "_blank",
      "noopener,noreferrer",
    );
  });
});
