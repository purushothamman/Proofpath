import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiClientError } from "../api/client";
import type {
  AssessmentAnalyticsSummaryResponse,
  AuditLogItem,
  JobSummary,
  Role,
  TenantPolicy,
  UserAdminView,
} from "../api/types";
import { useAuth } from "../auth/AuthContext";

type Tab = "dlq" | "review" | "skills" | "users" | "policy" | "audit";

export function AdminConsole() {
  const { api } = useAuth();
  const [tab, setTab] = useState<Tab>("dlq");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // DLQ, manual review & skill readiness state
  const [dlqJobs, setDlqJobs] = useState<JobSummary[]>([]);
  const [reviewJobs, setReviewJobs] = useState<JobSummary[]>([]);
  const [reviewingJobId, setReviewingJobId] = useState<string | null>(null);
  const [skillSummary, setSkillSummary] = useState<AssessmentAnalyticsSummaryResponse | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [replayReason, setReplayReason] = useState("");

  // Users state
  const [users, setUsers] = useState<UserAdminView[]>([]);
  const [userQuery, setUserQuery] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState<Role>("placement_officer");
  const [newPassword, setNewPassword] = useState("");
  const [rollNumber, setRollNumber] = useState("");
  const [department, setDepartment] = useState("CSE");
  const [graduationYear, setGraduationYear] = useState(2027);

  // Policy state
  const [policy, setPolicy] = useState<TenantPolicy | null>(null);

  // Audit logs state
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [auditAction, setAuditAction] = useState("");

  const loadDlq = useCallback(async () => {
    setError(null);
    try {
      const resp = await api.listJobs({ status: ["DEAD_LETTER"], limit: 100 });
      // Sort error_retryable=true first per §7.4
      const sorted = [...resp.items].sort(
        (a, b) => Number(Boolean(b.error_retryable)) - Number(Boolean(a.error_retryable)),
      );
      setDlqJobs(sorted);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api]);

  const loadReview = useCallback(async () => {
    setError(null);
    try {
      const resp = await api.listJobs({ verification_level: "MANUAL_REVIEW", limit: 100 });
      setReviewJobs(resp.items);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api]);

  const loadSkillSummary = useCallback(async () => {
    setError(null);
    try {
      setSkillSummary(await api.getAssessmentSummary());
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api]);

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

  const loadUsers = useCallback(async () => {
    setError(null);
    try {
      const resp = await api.listUsers({ q: userQuery || undefined, limit: 100 });
      setUsers(resp.items);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api, userQuery]);

  const loadPolicy = useCallback(async () => {
    setError(null);
    try {
      const resp = await api.getPolicy();
      setPolicy(resp.effective);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api]);

  const loadAudit = useCallback(async () => {
    setError(null);
    try {
      const resp = await api.listAuditLogs({ action: auditAction || undefined, limit: 50 });
      setAuditLogs(resp.items);
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }, [api, auditAction]);

  useEffect(() => {
    void loadDlq();
  }, [loadDlq]);

  async function handleSingleReplay(jobId: string) {
    setError(null);
    setNotice(null);
    try {
      const res = await api.replayJob(jobId, replayReason.trim());
      setNotice(`Replayed ${res.job_id} (replay_count=${res.replay_count})`);
      await loadDlq();
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleBulkReplay() {
    if (selectedIds.length === 0) return;
    setError(null);
    setNotice(null);
    try {
      const res = await api.bulkReplayJobs(selectedIds, replayReason.trim());
      const okCount = res.results.filter((r) => r.outcome === "REPLAYED").length;
      setNotice(`Bulk replay: ${okCount}/${res.results.length} replayed`);
      setSelectedIds([]);
      await loadDlq();
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleCreateUser(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await api.createUser({
        email: newEmail.trim(),
        full_name: newName.trim(),
        role: newRole,
        initial_password: newPassword,
        student_profile:
          newRole === "student"
            ? {
                roll_number: rollNumber.trim(),
                department: department.trim().toUpperCase(),
                program: "BTECH",
                graduation_year: graduationYear,
              }
            : null,
      });
      setNotice(`Created user ${created.email}`);
      setNewEmail("");
      setNewName("");
      setNewPassword("");
      await loadUsers();
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleToggleActive(user: UserAdminView) {
    setError(null);
    setNotice(null);
    try {
      await api.patchUser(user.user_id, { is_active: !user.is_active });
      await loadUsers();
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  async function handleSavePolicy(e: FormEvent) {
    e.preventDefault();
    if (!policy) return;
    setError(null);
    setNotice(null);
    try {
      const updated = await api.updatePolicy(policy);
      setPolicy(updated.effective);
      setNotice("Tenant policy updated.");
    } catch (err) {
      if (err instanceof ApiClientError) setError(`${err.code}: ${err.message}`);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {(
          [
            ["dlq", "Dead-Letter Queue"],
            ["review", "Manual Review"],
            ["skills", "Skill Readiness"],
            ["users", "Users"],
            ["policy", "Policy"],
            ["audit", "Audit Logs"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              setTab(key);
              if (key === "dlq") void loadDlq();
              if (key === "review") void loadReview();
              if (key === "skills") void loadSkillSummary();
              if (key === "users") void loadUsers();
              if (key === "policy") void loadPolicy();
              if (key === "audit") void loadAudit();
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

      {tab === "dlq" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-end gap-3">
            <div className="flex-1">
              <label htmlFor="replay_reason" className="block text-xs font-medium text-slate-600">
                Replay Audit Reason (required, min 3 chars)
              </label>
              <input
                id="replay_reason"
                value={replayReason}
                onChange={(e) => setReplayReason(e.target.value)}
                placeholder="Outage resolved"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <button
              type="button"
              disabled={selectedIds.length === 0 || replayReason.trim().length < 3}
              onClick={() => void handleBulkReplay()}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
            >
              Bulk Replay ({selectedIds.length})
            </button>
          </div>

          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-2">Sel</th>
                  <th className="py-2 pr-4">File</th>
                  <th className="py-2 pr-4">Error Code</th>
                  <th className="py-2 pr-4">Retryable</th>
                  <th className="py-2">Action</th>
                </tr>
              </thead>
              <tbody>
                {dlqJobs.map((j) => (
                  <tr key={j.job_id} className="border-b border-slate-100">
                    <td className="py-2 pr-2">
                      <input
                        type="checkbox"
                        aria-label={`Select ${j.job_id}`}
                        checked={selectedIds.includes(j.job_id)}
                        onChange={(e) =>
                          setSelectedIds((prev) =>
                            e.target.checked
                              ? [...prev, j.job_id]
                              : prev.filter((id) => id !== j.job_id),
                          )
                        }
                      />
                    </td>
                    <td className="py-2 pr-4 font-medium">{j.original_filename}</td>
                    <td className="py-2 pr-4 text-red-700">{j.error_code ?? "UNKNOWN"}</td>
                    <td className="py-2 pr-4">{j.error_retryable ? "Yes" : "No"}</td>
                    <td className="py-2">
                      <button
                        type="button"
                        disabled={replayReason.trim().length < 3}
                        onClick={() => void handleSingleReplay(j.job_id)}
                        className="text-xs font-medium text-indigo-600 hover:underline disabled:opacity-40"
                      >
                        Replay
                      </button>
                    </td>
                  </tr>
                ))}
                {dlqJobs.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-4 text-center text-slate-500">
                      No DEAD_LETTER jobs.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "review" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-900">Manual Review Queue</h2>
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
                      <td className="py-2 pr-4">
                        <div className="font-medium text-slate-900">
                          {j.submitted_by.full_name ?? j.submitted_by.user_id}
                        </div>
                        <div className="text-xs text-slate-500">{j.submitted_by.roll_number ?? ""}</div>
                      </td>
                      <td className="py-2 pr-4 text-slate-800">{j.original_filename}</td>
                      <td className="py-2 pr-4 text-xs">
                        <div className="font-medium text-slate-800">{j.document_type ?? "—"}</div>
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
                          <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs text-emerald-700">
                            No risk flags
                          </span>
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
            <div>
              <h3 className="text-xs font-semibold uppercase text-slate-500">
                Institutional Weak Skills (&lt;70%)
              </h3>
              <div className="mt-2 flex flex-wrap gap-2">
                {skillSummary.weak_skills.map((w) => (
                  <span
                    key={w.skill}
                    className="rounded-full bg-red-50 px-2.5 py-0.5 text-xs font-medium text-red-800"
                  >
                    {w.skill}: {w.avg_proficiency}% ({w.student_count} student
                    {w.student_count > 1 ? "s" : ""})
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Student</th>
                  <th className="py-2 pr-4">Certificate</th>
                  <th className="py-2 pr-4">Certificate Status</th>
                  <th className="py-2 pr-4">Assessed Proficiency</th>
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
                {skillSummary.recent_assessments.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-4 text-center text-slate-500">
                      No AI skill assessments yet.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "users" && (
        <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <form onSubmit={handleCreateUser} className="grid gap-3 sm:grid-cols-4">
            <input
              required
              placeholder="Email"
              value={newEmail}
              onChange={(e) => setNewEmail(e.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
            <input
              required
              placeholder="Full Name"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
            <select
              value={newRole}
              onChange={(e) => setNewRole(e.target.value as Role)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm"
            >
              <option value="placement_officer">placement_officer</option>
              <option value="student">student</option>
              <option value="admin">admin</option>
            </select>
            <input
              required
              minLength={12}
              type="password"
              placeholder="Initial password (12+)"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
            {newRole === "student" && (
              <>
                <input
                  required
                  placeholder="Roll Number"
                  value={rollNumber}
                  onChange={(e) => setRollNumber(e.target.value)}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                />
                <input
                  required
                  placeholder="Department (CSE)"
                  value={department}
                  onChange={(e) => setDepartment(e.target.value)}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                />
                <input
                  required
                  type="number"
                  value={graduationYear}
                  onChange={(e) => setGraduationYear(Number(e.target.value))}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                />
              </>
            )}
            <button
              type="submit"
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white"
            >
              Create User
            </button>
          </form>

          <div className="flex gap-2">
            <input
              placeholder="Search users..."
              value={userQuery}
              onChange={(e) => setUserQuery(e.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
            <button
              type="button"
              onClick={() => void loadUsers()}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            >
              Search
            </button>
          </div>

          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                <th className="py-2 pr-4">Email</th>
                <th className="py-2 pr-4">Role</th>
                <th className="py-2 pr-4">Active</th>
                <th className="py-2">Action</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.user_id} className="border-b border-slate-100">
                  <td className="py-2 pr-4">{u.email}</td>
                  <td className="py-2 pr-4">{u.role}</td>
                  <td className="py-2 pr-4">{u.is_active ? "Active" : "Inactive"}</td>
                  <td className="py-2">
                    <button
                      type="button"
                      onClick={() => void handleToggleActive(u)}
                      className="text-xs font-medium text-indigo-600 hover:underline"
                    >
                      {u.is_active ? "Deactivate" : "Reactivate"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {tab === "policy" && policy && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <form onSubmit={handleSavePolicy} className="grid gap-4 sm:grid-cols-3">
            <div>
              <label htmlFor="pol_quota" className="block text-xs font-medium text-slate-600">
                Daily Upload Limit / Student
              </label>
              <input
                id="pol_quota"
                type="number"
                value={policy.daily_upload_limit_per_student}
                onChange={(e) =>
                  setPolicy({ ...policy, daily_upload_limit_per_student: Number(e.target.value) })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="pol_conf" className="block text-xs font-medium text-slate-600">
                Auto-Verify Min Confidence
              </label>
              <input
                id="pol_conf"
                type="number"
                step="0.01"
                value={policy.auto_verify_min_confidence}
                onChange={(e) =>
                  setPolicy({ ...policy, auto_verify_min_confidence: Number(e.target.value) })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div>
              <label htmlFor="pol_replays" className="block text-xs font-medium text-slate-600">
                Max Replays / Job
              </label>
              <input
                id="pol_replays"
                type="number"
                value={policy.max_replays_per_job}
                onChange={(e) =>
                  setPolicy({ ...policy, max_replays_per_job: Number(e.target.value) })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>
            <div className="sm:col-span-3">
              <button
                type="submit"
                className="rounded-lg bg-indigo-600 px-4 py-1.5 text-sm font-medium text-white"
              >
                Save Policy
              </button>
            </div>
          </form>
        </section>
      )}

      {tab === "audit" && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="flex gap-2">
            <input
              placeholder="Filter action (e.g. JOB_REPLAY_REQUESTED)"
              value={auditAction}
              onChange={(e) => setAuditAction(e.target.value)}
              className="w-72 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
            />
            <button
              type="button"
              onClick={() => void loadAudit()}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white"
            >
              Filter
            </button>
          </div>
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <th className="py-2 pr-4">Action</th>
                  <th className="py-2 pr-4">Role</th>
                  <th className="py-2 pr-4">Resource</th>
                  <th className="py-2">Occurred At</th>
                </tr>
              </thead>
              <tbody>
                {auditLogs.map((a) => (
                  <tr key={a.audit_id} className="border-b border-slate-100">
                    <td className="py-2 pr-4 font-medium">{a.action}</td>
                    <td className="py-2 pr-4">{a.actor_role}</td>
                    <td className="py-2 pr-4 text-slate-600">
                      {a.resource_type} {a.resource_id ?? ""}
                    </td>
                    <td className="py-2 text-slate-500">{a.occurred_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
