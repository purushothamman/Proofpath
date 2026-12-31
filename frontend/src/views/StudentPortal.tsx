import { useCallback, useEffect, useState } from "react";
import type { DragEvent, FormEvent } from "react";
import { ApiClientError } from "../api/client";
import type {
  CredentialItem,
  CredentialType,
  DocumentBucket,
  JobStatus,
  JobSummary,
} from "../api/types";
import { useAuth } from "../auth/AuthContext";

const TERMINAL_STATUSES = new Set<JobStatus>([
  "COMPLETED",
  "DUPLICATE_SKIPPED",
  "DEAD_LETTER",
  "REJECTED",
]);

const HINT_OPTIONS: Array<{ value: "" | CredentialType; label: string }> = [
  { value: "", label: "Auto-detect" },
  { value: "COURSE_CERTIFICATION", label: "Course Certificate" },
  { value: "COMPETITION_AWARD", label: "Hackathon / Competition Certificate" },
  { value: "INTERNSHIP_CERTIFICATE", label: "Internship Completion Letter" },
  { value: "RESUME", label: "Resume (Career Profile)" },
  { value: "OTHER", label: "Internship Offer / Other" },
];

type BucketTab = "VERIFIED_CREDENTIAL" | "CAREER_PROFILE" | "PLACEMENT_RECORD";

function badgeClass(status: JobStatus): string {
  switch (status) {
    case "COMPLETED":
      return "bg-emerald-100 text-emerald-800";
    case "DUPLICATE_SKIPPED":
      return "bg-amber-100 text-amber-800";
    case "DEAD_LETTER":
    case "REJECTED":
      return "bg-red-100 text-red-800";
    default:
      return "bg-indigo-100 text-indigo-800";
  }
}

function levelBadgeClass(level: string): string {
  switch (level) {
    case "AUTO_VERIFIED":
      return "bg-emerald-100 text-emerald-800";
    case "MANUAL_REVIEW":
    case "NEEDS_REVIEW":
      return "bg-amber-100 text-amber-800";
    case "OFFER_RECORDED":
      return "bg-sky-100 text-sky-800";
    default:
      return "bg-slate-100 text-slate-700";
  }
}

function resolveBucket(item: CredentialItem): DocumentBucket {
  if (item.document_bucket) return item.document_bucket;
  if (item.credential_type === "RESUME") return "CAREER_PROFILE";
  return "VERIFIED_CREDENTIAL";
}

export function StudentPortal() {
  const { api } = useAuth();
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [hint, setHint] = useState<"" | CredentialType>("");
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [credentials, setCredentials] = useState<CredentialItem[]>([]);
  const [bucketTab, setBucketTab] = useState<BucketTab>("VERIFIED_CREDENTIAL");

  const loadData = useCallback(async () => {
    try {
      const [jobsResp, credsResp] = await Promise.all([
        api.listJobs({ limit: 50 }),
        api.listCredentials({ limit: 50 }),
      ]);
      setJobs(jobsResp.items);
      setCredentials(credsResp.items);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(`${err.code}: ${err.message}`);
      }
    }
  }, [api]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Poll every 3s while any visible job is non-terminal; stop automatically when all are terminal.
  const hasNonTerminal = jobs.some((j) => !TERMINAL_STATUSES.has(j.status));
  useEffect(() => {
    if (!hasNonTerminal) return;
    const timer = window.setInterval(() => {
      void loadData();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasNonTerminal, loadData]);

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!selectedFile) return;
    setError(null);
    setMessage(null);
    setUploading(true);
    try {
      const accepted = await api.submitCredential(selectedFile, hint || null);
      setMessage(`Queued job ${accepted.job_id} (${accepted.status})`);
      setSelectedFile(null);
      await loadData();
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(`${err.code}: ${err.message}`);
      } else {
        setError("Upload failed.");
      }
    } finally {
      setUploading(false);
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    const file = e.dataTransfer.files[0];
    if (file) setSelectedFile(file);
  }

  async function handlePreview(jobId: string) {
    setError(null);
    try {
      const { url } = await api.getPreviewUrl(jobId);
      window.open(url, "_blank", "noopener,noreferrer");
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(`${err.code}: ${err.message}`);
      }
    }
  }

  const verifiedItems = credentials.filter((c) => resolveBucket(c) === "VERIFIED_CREDENTIAL");
  const careerItems = credentials.filter((c) => resolveBucket(c) === "CAREER_PROFILE");
  const placementItems = credentials.filter((c) => resolveBucket(c) === "PLACEMENT_RECORD");
  const rejectedJobs = jobs.filter((j) => j.status === "REJECTED");

  return (
    <div className="space-y-6">
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="text-base font-semibold text-slate-900">Upload Credential</h2>
        <form onSubmit={handleUpload} className="mt-4 space-y-4">
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            className={`rounded-lg border-2 border-dashed p-6 text-center transition ${
              dragging ? "border-indigo-500 bg-indigo-50" : "border-slate-300 bg-slate-50"
            }`}
          >
            <p className="text-sm text-slate-600">
              {selectedFile
                ? `Selected: ${selectedFile.name}`
                : "Drag and drop a PDF, PNG, or JPEG here, or choose a file"}
            </p>
            <input
              aria-label="Credential file"
              type="file"
              accept=".pdf,.png,.jpg,.jpeg"
              onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
              className="mt-3 text-sm text-slate-600"
            />
          </div>

          <div className="flex flex-wrap items-end gap-4">
            <div>
              <label htmlFor="doc_hint" className="block text-xs font-medium text-slate-600">
                Document Type Hint (optional)
              </label>
              <select
                id="doc_hint"
                value={hint}
                onChange={(e) => setHint(e.target.value as "" | CredentialType)}
                className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                {HINT_OPTIONS.map((opt) => (
                  <option key={opt.value || "auto"} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="submit"
              disabled={!selectedFile || uploading}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              {uploading ? "Uploading..." : "Submit for Verification"}
            </button>
          </div>
        </form>
        {message && (
          <p className="mt-3 text-sm text-emerald-700" role="status">
            {message}
          </p>
        )}
        {error && (
          <p className="mt-3 text-sm text-red-700" role="alert">
            {error}
          </p>
        )}
        {rejectedJobs.length > 0 && (
          <div
            role="alert"
            className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800"
          >
            {rejectedJobs.length} upload{rejectedJobs.length > 1 ? "s were" : " was"} rejected as an
            unsupported or sensitive document ({rejectedJobs[0].original_filename}:{" "}
            {rejectedJobs[0].error_code ?? "INVALID_DOCUMENT_TYPE"}). The file was deleted from
            storage for privacy.
          </div>
        )}
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">Submission Status</h2>
          <span className="text-xs text-slate-500">
            {hasNonTerminal ? "Polling every 3s…" : "All jobs terminal"}
          </span>
        </div>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                <th className="py-2 pr-4">File</th>
                <th className="py-2 pr-4">Status</th>
                <th className="py-2 pr-4">Type / Bucket</th>
                <th className="py-2 pr-4">Verification</th>
                <th className="py-2 pr-4">Attempts</th>
                <th className="py-2">Proof</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.job_id} className="border-b border-slate-100">
                  <td className="py-2 pr-4 font-medium text-slate-800">{job.original_filename}</td>
                  <td className="py-2 pr-4">
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${badgeClass(job.status)}`}>
                      {job.status}
                    </span>
                  </td>
                  <td className="py-2 pr-4 text-xs text-slate-600">
                    <div>{job.document_type ?? "—"}</div>
                    <div className="text-slate-400">{job.document_bucket ?? ""}</div>
                  </td>
                  <td className="py-2 pr-4 text-slate-600">
                    {job.status === "REJECTED"
                      ? job.error_code ?? "INVALID_DOCUMENT_TYPE"
                      : job.verification_level ?? "—"}
                  </td>
                  <td className="py-2 pr-4 text-slate-600">{job.attempt_count}</td>
                  <td className="py-2">
                    {job.status === "REJECTED" ? (
                      <span className="text-xs text-red-600">Deleted</span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => void handlePreview(job.job_id)}
                        className="text-xs font-medium text-indigo-600 hover:underline"
                      >
                        Preview
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {jobs.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-4 text-center text-slate-500">
                    No submissions yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
          {(
            [
              ["VERIFIED_CREDENTIAL", `Verified Credentials (${verifiedItems.length})`],
              ["CAREER_PROFILE", `Career Profile (Resume) (${careerItems.length})`],
              ["PLACEMENT_RECORD", `Placement Records (Offers) (${placementItems.length})`],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setBucketTab(key)}
              className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
                bucketTab === key
                  ? "bg-indigo-600 text-white"
                  : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {bucketTab === "VERIFIED_CREDENTIAL" && (
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            {verifiedItems.map((cred) => (
              <div key={cred.job_id} className="rounded-lg border border-slate-200 p-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="font-medium text-slate-900">{cred.title}</h3>
                    <p className="text-xs text-slate-500">
                      {cred.issuer_name ?? "Issuer pending"} ·{" "}
                      {cred.document_type ?? cred.credential_type}
                    </p>
                  </div>
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs font-medium ${levelBadgeClass(cred.verification_level)}`}
                  >
                    {cred.verification_level}
                  </span>
                </div>
                {cred.skills.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1">
                    {cred.skills.map((s) => (
                      <span
                        key={s.name_normalized}
                        className="rounded bg-emerald-50 px-2 py-0.5 text-xs text-emerald-800"
                      >
                        {s.name}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
            {verifiedItems.length === 0 && (
              <p className="text-sm text-slate-500">No verified credentials yet.</p>
            )}
          </div>
        )}

        {bucketTab === "CAREER_PROFILE" && (
          <div className="mt-4 space-y-3">
            <p className="text-xs text-slate-500">
              Skills listed in resumes are self-declared claims only and are not verified until
              supported by certificates or assessments.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              {careerItems.map((cred) => (
                <div key={cred.job_id} className="rounded-lg border border-slate-200 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h3 className="font-medium text-slate-900">{cred.title}</h3>
                      <p className="text-xs text-slate-500">Self-declared Career Profile</p>
                    </div>
                    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700">
                      Claimed Only — Not Verified
                    </span>
                  </div>
                  {cred.skills.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1">
                      {cred.skills.map((s) => (
                        <span
                          key={s.name_normalized}
                          className="rounded border border-dashed border-slate-300 bg-slate-50 px-2 py-0.5 text-xs text-slate-700"
                        >
                          {s.name}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              {careerItems.length === 0 && (
                <p className="text-sm text-slate-500">No resumes uploaded yet.</p>
              )}
            </div>
          </div>
        )}

        {bucketTab === "PLACEMENT_RECORD" && (
          <div className="mt-4 space-y-3">
            <p className="text-xs text-slate-500">
              Placement records (internship offers) are private to you and your college placement
              cell. They are never shared with external recruiters and do not award skill badges.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              {placementItems.map((cred) => (
                <div key={cred.job_id} className="rounded-lg border border-sky-200 bg-sky-50/40 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h3 className="font-medium text-slate-900">{cred.title}</h3>
                      <p className="text-xs text-slate-500">
                        {cred.issuer_name ?? "Employer recorded"} · Private (Not Shareable)
                      </p>
                    </div>
                    <span className="rounded-full bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-800">
                      {cred.verification_level}
                    </span>
                  </div>
                </div>
              ))}
              {placementItems.length === 0 && (
                <p className="text-sm text-slate-500">No placement offer records yet.</p>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
