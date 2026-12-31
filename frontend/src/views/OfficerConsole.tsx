import { useState } from "react";
import type { FormEvent } from "react";
import { ApiClientError } from "../api/client";
import type {
  AssessmentAnalyticsSummaryResponse,
  FairnessAuditRow,
  JobSummary,
  NaacNirfResponse,
  ShortlistResponse,
  SkillGapCell,
} from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { StudentEvidenceModal } from "./StudentEvidenceModal";

type Tab = "shortlists" | "review" | "skills" | "skill-gap" | "fairness" | "naac";

function gapBadge(band: string): string {
  switch (band) {
    case "CRITICAL":
      return "bg-red-100 text-red-800";
    case "HIGH":
      return "bg-amber-100 text-amber-800";
    case "MODERATE":
      return "bg-yellow-100 text-yellow-800";
    case "LOW":
      return "bg-emerald-100 text-emerald-800";
    default:
      return "bg-slate-100 text-slate-600";
  }
}

export function OfficerConsole() {
  const { api } = useAuth();
  const [tab, setTab] = useState<Tab>("shortlists");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Shortlist state
  const [skillsInput, setSkillsInput] = useState("python, sql");
  const [matchMode, setMatchMode] = useState<"all" | "any">("all");
  const [deptFilter, setDeptFilter] = useState("");
  const [gradYearFilter, setGradYearFilter] = useState("");
  const [minEvidence, setMinEvidence] = useState(1);
  const [shortlists, setShortlists] = useState<ShortlistResponse | null>(null);
  const [evidenceStudentId, setEvidenceStudentId] = useState<string | null>(null);

  // Skill gap state
  const [gapCells, setGapCells] = useState<SkillGapCell[]>([]);

  // Fairness state
  const [fairnessDim, setFairnessDim] = useState<
    "" | "GENDER" | "SOCIAL_CATEGORY" | "DEPARTMENT" | "DOCUMENT_TYPE"
  >("");
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [fairnessRows, setFairnessRows] = useState<FairnessAuditRow[]>([]);

  // NAAC/NIRF state
  const [academicYear, setAcademicYear] = useState("2026-27");
  const [naacDept, setNaacDept] = useState("ALL");
  const [naacData, setNaacData] = useState<NaacNirfResponse | null>(null);

  // Manual review & skill readiness state
  const [reviewJobs, setReviewJobs] = useState<JobSummary[]>([]);
  const [reviewingJobId, setReviewingJobId] = useState<string | null>(null);
  const [skillSummary, setSkillSummary] = useState<AssessmentAnalyticsSummaryResponse | null>(null);

  async function loadReview() {
    setError(null);
    try {
      const resp = await api.listJobs({ verification_level: "MANUAL_REVIEW", limit: 100 });
      setReviewJobs(resp.items);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function loadSkillSummary() {
    setError(null);
    try {
      setSkillSummary(await api.getAssessmentSummary());
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function runShortlistSearch(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const resp = await api.getShortlists({
        skills: skillsInput,
        match: matchMode,
        department: deptFilter.trim() || undefined,
        graduation_year: gradYearFilter ? Number(gradYearFilter) : undefined,
        min_evidence: minEvidence,
      });
      setShortlists(resp);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function loadSkillGap() {
    setError(null);
    try {
      const resp = await api.getSkillGap({
        department: deptFilter.trim() || undefined,
        graduation_year: gradYearFilter ? Number(gradYearFilter) : undefined,
      });
      setGapCells(resp.cells);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function loadFairness() {
    setError(null);
    try {
      const resp = await api.getFairness({
        audit_dimension: fairnessDim || undefined,
        flagged_only: flaggedOnly,
      });
      setFairnessRows(resp.rows);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function loadNaac(e?: FormEvent) {
    e?.preventDefault();
    setError(null);
    try {
      const resp = await api.getNaacNirfSummary({
        academic_year: academicYear,
        department: naacDept || "ALL",
      });
      setNaacData(resp);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleCsvDownload() {
    setError(null);
    try {
      const { blob, filename } = await api.downloadNaacNirfCsv({
        academic_year: academicYear,
        department: naacDept || "ALL",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handlePreview(jobId: string) {
    setError(null);
    try {
      const { url } = await api.getPreviewUrl(jobId);
      window.open(url, "_blank", "noopener,noreferrer");
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleReviewDecision(jobId: string, decision: "APPROVE" | "REJECT") {
    let note: string | null = null;
    if (decision === "REJECT") {
      const reason = window.prompt("Optional short reason for rejecting this submission:");
      if (reason === null) return;
      note = reason.trim() || null;
    }
    setError(null);
    setNotice(null);
    setReviewingJobId(jobId);
    try {
      await api.reviewJob(jobId, { decision, note });
      setNotice(
        decision === "APPROVE"
          ? "Submission approved and marked MANUALLY_VERIFIED."
          : "Submission rejected.",
      );
      await loadReview();
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    } finally {
      setReviewingJobId(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {(
          [
            ["shortlists", "Shortlists"],
            ["review", "Manual Review"],
            ["skills", "Skill Readiness"],
            ["skill-gap", "Skill-Gap Heatmap"],
            ["fairness", "Fairness Audit"],
            ["naac", "NAAC / NIRF"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              setTab(key);
              if (key === "review") void loadReview();
              if (key === "skills") void loadSkillSummary();
              if (key === "skill-gap") void loadSkillGap();
              if (key === "fairness") void loadFairness();
              if (key === "naac") void loadNaac();
            }}
            className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
              tab === key
                ? "bg-indigo-600 text-white"
                : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {notice && (
        <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {error}
        </div>
      )}

      {tab === "shortlists" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <form onSubmit={runShortlistSearch} className="flex flex-wrap items-end gap-3">
            <div>
              <label htmlFor="skills_input" className="block text-xs font-medium text-slate-600">
                Skills (comma-separated)
              </label>
              <input
                id="skills_input"
                value={skillsInput}
                onChange={(e) => setSkillsInput(e.target.value)}
                className="mt-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="match_mode" className="block text-xs font-medium text-slate-600">
                Match
              </label>
              <select
                id="match_mode"
                value={matchMode}
                onChange={(e) => setMatchMode(e.target.value as "all" | "any")}
                className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
              >
                <option value="all">all</option>
                <option value="any">any</option>
              </select>
            </div>
            <div>
              <label htmlFor="dept_filter" className="block text-xs font-medium text-slate-600">
                Department
              </label>
              <input
                id="dept_filter"
                value={deptFilter}
                onChange={(e) => setDeptFilter(e.target.value)}
                placeholder="CSE"
                className="mt-1 w-24 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="grad_filter" className="block text-xs font-medium text-slate-600">
                Grad Year
              </label>
              <input
                id="grad_filter"
                type="number"
                value={gradYearFilter}
                onChange={(e) => setGradYearFilter(e.target.value)}
                placeholder="2027"
                className="mt-1 w-24 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="min_ev" className="block text-xs font-medium text-slate-600">
                Min Evidence
              </label>
              <input
                id="min_ev"
                type="number"
                min={1}
                value={minEvidence}
                onChange={(e) => setMinEvidence(Number(e.target.value) || 1)}
                className="mt-1 w-20 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <button
              type="submit"
              className="rounded-lg bg-indigo-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-indigo-700"
            >
              Search Shortlists
            </button>
          </form>

          {shortlists && (
            <div className="mt-4 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                    <th className="py-2 pr-4">Student</th>
                    <th className="py-2 pr-4">Cohort</th>
                    <th className="py-2 pr-4">Matched Skills</th>
                    <th className="py-2">Proof</th>
                  </tr>
                </thead>
                <tbody>
                  {shortlists.items.map((st) => (
                    <tr key={st.student_id} className="border-b border-slate-100">
                      <td className="py-2 pr-4 font-medium">
                        {st.full_name} ({st.roll_number})
                      </td>
                      <td className="py-2 pr-4 text-slate-600">
                        {st.department} · {st.graduation_year}
                      </td>
                      <td className="py-2 pr-4">
                        <div className="flex flex-wrap gap-1.5">
                          {st.matched_skills.map((ms) => (
                            <span
                              key={ms.skill}
                              className="inline-flex items-center gap-1 rounded bg-emerald-50 px-2 py-0.5 text-xs text-emerald-800"
                            >
                              {ms.skill} ({ms.evidence_count}) · Machine-verified
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="py-2">
                        {st.student_verified_credential_count > 0 && (
                          <button
                            type="button"
                            onClick={() => setEvidenceStudentId(st.student_id)}
                            className="text-xs font-medium text-indigo-600 hover:underline"
                          >
                            View Proof
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                  {shortlists.items.length === 0 && (
                    <tr>
                      <td colSpan={4} className="py-4 text-center text-slate-500">
                        No matching candidates.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {tab === "review" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold">Internship &amp; Manual Review Queue</h2>
            <button
              type="button"
              onClick={() => void loadReview()}
              className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium"
            >
              Refresh
            </button>
          </div>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Student</th>
                  <th className="py-2 pr-4">File</th>
                  <th className="py-2 pr-4">Type / Bucket</th>
                  <th className="py-2 pr-4">Risk Flags</th>
                  <th className="py-2">Proof</th>
                </tr>
              </thead>
              <tbody>
                {reviewJobs.map((j) => {
                  const flags = j.risk_flags ?? [];
                  return (
                    <tr key={j.job_id} className="border-b border-slate-100">
                      <td className="py-2 pr-4 font-medium">
                        {j.submitted_by.full_name ?? j.submitted_by.user_id}
                      </td>
                      <td className="py-2 pr-4">{j.original_filename}</td>
                      <td className="py-2 pr-4 text-xs">
                        <div>{j.document_type ?? "—"}</div>
                        <div className="text-slate-500">{j.document_bucket ?? "—"}</div>
                      </td>
                      <td className="py-2 pr-4">
                        {flags.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {flags.map((flag) => (
                              <span
                                key={flag}
                                className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-900"
                              >
                                {flag}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-xs text-emerald-700">No risk flags</span>
                        )}
                      </td>
                      <td className="py-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => void handlePreview(j.job_id)}
                            className="text-xs font-medium text-indigo-600 hover:underline"
                          >
                            Preview
                          </button>
                          <button
                            type="button"
                            disabled={reviewingJobId === j.job_id}
                            onClick={() => void handleReviewDecision(j.job_id, "APPROVE")}
                            className="rounded bg-emerald-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                          >
                            Approve
                          </button>
                          <button
                            type="button"
                            disabled={reviewingJobId === j.job_id}
                            onClick={() => void handleReviewDecision(j.job_id, "REJECT")}
                            className="rounded bg-red-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
                          >
                            Reject
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {reviewJobs.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-4 text-center text-slate-500">
                      No submissions awaiting manual review.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "skills" && skillSummary && (
        <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap gap-3 text-sm">
            <span className="rounded-lg bg-slate-100 px-3 py-1.5 font-medium">
              Completed: {skillSummary.total_completed}
            </span>
            <span className="rounded-lg bg-indigo-50 px-3 py-1.5 font-medium text-indigo-800">
              Avg Proficiency: {skillSummary.avg_proficiency ?? "—"}%
            </span>
            <span className="rounded-lg bg-amber-50 px-3 py-1.5 font-medium text-amber-800">
              Integrity Flagged: {skillSummary.flagged_count}
            </span>
          </div>
          {skillSummary.weak_skills.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {skillSummary.weak_skills.map((w) => (
                <span
                  key={w.skill}
                  className="rounded-full bg-red-50 px-2.5 py-0.5 text-xs font-medium text-red-800"
                >
                  {w.skill}: {w.avg_proficiency}% ({w.student_count})
                </span>
              ))}
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Student</th>
                  <th className="py-2 pr-4">Certificate</th>
                  <th className="py-2 pr-4">Cert Status</th>
                  <th className="py-2 pr-4">Assessed %</th>
                  <th className="py-2">Integrity</th>
                </tr>
              </thead>
              <tbody>
                {skillSummary.recent_assessments.map((a) => (
                  <tr key={a.assessment_id} className="border-b border-slate-100">
                    <td className="py-2 pr-4 font-medium">
                      {a.student.full_name ?? a.student.user_id}
                    </td>
                    <td className="py-2 pr-4">{a.certificate_title}</td>
                    <td className="py-2 pr-4 text-xs text-slate-600">
                      {a.certificate_verification_level ?? "—"}
                    </td>
                    <td className="py-2 pr-4 font-semibold">
                      {a.overall_proficiency !== null ? `${a.overall_proficiency}%` : a.status}
                    </td>
                    <td className="py-2">
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                          a.integrity_status === "FLAGGED"
                            ? "bg-amber-100 text-amber-800"
                            : "bg-emerald-100 text-emerald-800"
                        }`}
                      >
                        {a.integrity_status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "skill-gap" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold">Skill-Gap Heatmap</h2>
            <button
              type="button"
              onClick={() => void loadSkillGap()}
              className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium"
            >
              Refresh
            </button>
          </div>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Cohort</th>
                  <th className="py-2 pr-4">Skill</th>
                  <th className="py-2 pr-4">Coverage</th>
                  <th className="py-2 pr-4">Gap Score</th>
                  <th className="py-2">Band</th>
                </tr>
              </thead>
              <tbody>
                {gapCells.map((c) => (
                  <tr
                    key={`${c.department}-${c.graduation_year}-${c.canonical_skill}`}
                    className="border-b border-slate-100"
                  >
                    <td className="py-2 pr-4">
                      {c.department} {c.graduation_year}
                    </td>
                    <td className="py-2 pr-4 font-medium">{c.canonical_skill}</td>
                    <td className="py-2 pr-4">
                      {c.students_with_skill}/{c.cohort_size} ({Math.round(c.coverage_ratio * 100)}%)
                    </td>
                    <td className="py-2 pr-4">{c.gap_score.toFixed(2)}</td>
                    <td className="py-2">
                      <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${gapBadge(c.gap_band)}`}>
                        {c.gap_band}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "fairness" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-center gap-3">
            <select
              aria-label="Audit dimension"
              value={fairnessDim}
              onChange={(e) =>
                setFairnessDim(
                  e.target.value as
                    | ""
                    | "GENDER"
                    | "SOCIAL_CATEGORY"
                    | "DEPARTMENT"
                    | "DOCUMENT_TYPE",
                )
              }
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
            >
              <option value="">All dimensions</option>
              <option value="GENDER">GENDER</option>
              <option value="SOCIAL_CATEGORY">SOCIAL_CATEGORY</option>
              <option value="DEPARTMENT">DEPARTMENT</option>
              <option value="DOCUMENT_TYPE">DOCUMENT_TYPE</option>
            </select>
            <label className="inline-flex items-center gap-1.5 text-sm text-slate-700">
              <input
                type="checkbox"
                checked={flaggedOnly}
                onChange={(e) => setFlaggedOnly(e.target.checked)}
              />
              Flagged only (REVIEW)
            </label>
            <button
              type="button"
              onClick={() => void loadFairness()}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white"
            >
              Apply
            </button>
          </div>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Dimension / Metric</th>
                  <th className="py-2 pr-4">Group</th>
                  <th className="py-2 pr-4">Rate</th>
                  <th className="py-2 pr-4">DIR</th>
                  <th className="py-2">Flag</th>
                </tr>
              </thead>
              <tbody>
                {fairnessRows.map((r) => (
                  <tr
                    key={`${r.graduation_year}-${r.audit_dimension}-${r.metric_name}-${r.group_value}`}
                    className={`border-b border-slate-100 ${
                      r.parity_flag === "REVIEW" ? "bg-red-50/50" : ""
                    }`}
                  >
                    <td className="py-2 pr-4">
                      {r.audit_dimension} · {r.metric_name}
                    </td>
                    <td className="py-2 pr-4 font-medium">
                      {r.group_value} (n={r.group_student_count})
                    </td>
                    <td className="py-2 pr-4">
                      {r.is_suppressed || r.rate === null
                        ? "Suppressed"
                        : `${(r.rate * 100).toFixed(1)}%`}
                    </td>
                    <td className="py-2 pr-4">
                      {r.is_suppressed || r.disparate_impact_ratio === null
                        ? "—"
                        : r.disparate_impact_ratio.toFixed(2)}
                    </td>
                    <td className="py-2">
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                          r.parity_flag === "REVIEW"
                            ? "bg-red-100 text-red-800"
                            : r.parity_flag === "INSUFFICIENT_DATA"
                              ? "bg-amber-100 text-amber-800"
                              : "bg-emerald-100 text-emerald-800"
                        }`}
                      >
                        {r.parity_flag}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "naac" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <form onSubmit={loadNaac} className="flex flex-wrap items-end gap-3">
            <div>
              <label htmlFor="acad_yr" className="block text-xs font-medium text-slate-600">
                Academic Year
              </label>
              <input
                id="acad_yr"
                value={academicYear}
                onChange={(e) => setAcademicYear(e.target.value)}
                className="mt-1 w-28 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="naac_dept" className="block text-xs font-medium text-slate-600">
                Department
              </label>
              <input
                id="naac_dept"
                value={naacDept}
                onChange={(e) => setNaacDept(e.target.value)}
                className="mt-1 w-24 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <button
              type="submit"
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white"
            >
              Load Summary
            </button>
            <button
              type="button"
              onClick={() => void handleCsvDownload()}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Download CSV
            </button>
          </form>

          {naacData && (
            <div className="mt-4 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                    <th className="py-2 pr-4">Metric</th>
                    <th className="py-2 pr-4">NAAC / NIRF Ref</th>
                    <th className="py-2 pr-4">Value</th>
                    <th className="py-2">Evidence Jobs</th>
                  </tr>
                </thead>
                <tbody>
                  {naacData.rows.map((r) => (
                    <tr key={`${r.department}-${r.metric_code}`} className="border-b border-slate-100">
                      <td className="py-2 pr-4 font-medium">{r.metric_label}</td>
                      <td className="py-2 pr-4 text-slate-600">
                        {r.naac_reference ?? r.nirf_reference ?? "—"}
                      </td>
                      <td className="py-2 pr-4">
                        {r.metric_value ?? "Suppressed"} {r.unit === "PERCENT" ? "%" : ""}
                      </td>
                      <td className="py-2">{r.evidence_job_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {evidenceStudentId && (
        <StudentEvidenceModal
          studentId={evidenceStudentId}
          skills={skillsInput}
          onClose={() => setEvidenceStudentId(null)}
        />
      )}
    </div>
  );
}
