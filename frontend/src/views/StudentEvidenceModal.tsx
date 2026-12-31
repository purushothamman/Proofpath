import { useEffect, useState } from "react";
import { ApiClientError } from "../api/client";
import type { StudentEvidenceCertificate, StudentEvidenceResponse } from "../api/types";
import { useAuth } from "../auth/AuthContext";

interface StudentEvidenceModalProps {
  studentId: string;
  skills: string;
  onClose: () => void;
}

export function StudentEvidenceModal({ studentId, skills, onClose }: StudentEvidenceModalProps) {
  const { api } = useAuth();
  const [data, setData] = useState<StudentEvidenceResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showOthers, setShowOthers] = useState(true);
  const [previewLoadingId, setPreviewLoadingId] = useState<string | null>(null);
  const [previewErrors, setPreviewErrors] = useState<Record<string, string>>({});

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .getStudentEvidence(studentId, skills.trim() || undefined)
      .then((resp) => {
        if (!cancelled) setData(resp);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiClientError) {
          setError(`${err.code}: ${err.message}`);
        } else {
          setError("Could not load student evidence.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [api, studentId, skills]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  async function handlePreview(jobId: string) {
    setPreviewLoadingId(jobId);
    setPreviewErrors((prev) => {
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
    try {
      const { url } = await api.getPreviewUrl(jobId);
      window.open(url, "_blank", "noopener,noreferrer");
    } catch (err) {
      const msg =
        err instanceof ApiClientError ? `${err.code}: ${err.message}` : "Failed to open PDF.";
      setPreviewErrors((prev) => ({ ...prev, [jobId]: msg }));
    } finally {
      setPreviewLoadingId(null);
    }
  }

  function renderCard(cert: StudentEvidenceCertificate, highlighted: boolean) {
    const matchedSet = new Set(cert.matched_skills.map((s) => s.toLowerCase()));
    const ass = cert.latest_assessment;
    const cardErr = previewErrors[cert.job_id];
    return (
      <article
        key={cert.job_id}
        className={`rounded-lg border p-4 ${
          highlighted ? "border-emerald-200 bg-emerald-50/30" : "border-slate-200 bg-white"
        }`}
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h4 className="font-medium text-slate-900">{cert.credential_title}</h4>
            <p className="text-xs text-slate-500">
              {cert.issuer ?? "Issuer N/A"} · {cert.document_type ?? "VERIFIED_CREDENTIAL"} ·{" "}
              {cert.filename}
            </p>
            <p className="mt-0.5 font-mono text-[11px] text-slate-400">
              SHA-256: {cert.file_sha256.slice(0, 12)}…
            </p>
          </div>
          <div className="flex flex-col items-end gap-1">
            <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-800">
              {cert.verification_level}
            </span>
            {ass && (
              <div className="flex items-center gap-1">
                <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-xs font-semibold text-indigo-800">
                  Assessed: {ass.overall_proficiency ?? 0}%
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                    ass.integrity_status === "FLAGGED"
                      ? "bg-amber-100 text-amber-800"
                      : "bg-slate-100 text-slate-700"
                  }`}
                >
                  {ass.integrity_status}
                </span>
              </div>
            )}
          </div>
        </div>

        {cert.skills.length > 0 && (
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            {cert.skills.map((skill) => {
              const isMatch = matchedSet.has(skill.toLowerCase());
              return (
                <span
                  key={skill}
                  className={`rounded px-2 py-0.5 text-xs ${
                    isMatch
                      ? "bg-emerald-600 font-medium text-white"
                      : "bg-slate-100 text-slate-700"
                  }`}
                >
                  {skill}
                </span>
              );
            })}
          </div>
        )}

        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            disabled={previewLoadingId === cert.job_id}
            onClick={() => void handlePreview(cert.job_id)}
            className="rounded-lg border border-indigo-200 bg-white px-3 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50"
          >
            {previewLoadingId === cert.job_id ? "Opening..." : "Preview PDF"}
          </button>
          {cardErr && <span className="text-xs text-red-600">{cardErr}</span>}
        </div>
      </article>
    );
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Student Verified Evidence"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="max-h-[88vh] w-full max-w-3xl overflow-y-auto rounded-xl bg-white p-6 shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 pb-4">
          <div>
            {data ? (
              <>
                <h2 className="text-lg font-semibold text-slate-900">
                  {data.full_name} ({data.roll_number})
                </h2>
                <p className="text-sm text-slate-500">
                  {data.department} · {data.graduation_year} ·{" "}
                  {data.total_verified_certificates} verified certificate
                  {data.total_verified_certificates === 1 ? "" : "s"}
                </p>
              </>
            ) : (
              <h2 className="text-lg font-semibold text-slate-900">Student Verified Evidence</h2>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Close
          </button>
        </div>

        <div className="mt-4 space-y-5">
          {loading && <p className="text-sm text-slate-500">Loading verified certificates…</p>}
          {error && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
              {error}
            </div>
          )}

          {data && (
            <>
              <section>
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  {data.searched_skills.length > 0
                    ? `Matched Certificates (${data.matched_certificates.length})`
                    : `Verified Certificates (${data.matched_certificates.length})`}
                </h3>
                <div className="mt-2 space-y-3">
                  {data.matched_certificates.map((cert) =>
                    renderCard(cert, data.searched_skills.length > 0),
                  )}
                  {data.matched_certificates.length === 0 && (
                    <p className="text-sm text-slate-500">
                      No verified certificates matched the searched skills.
                    </p>
                  )}
                </div>
              </section>

              {data.other_certificates.length > 0 && (
                <section className="border-t border-slate-200 pt-4">
                  <button
                    type="button"
                    onClick={() => setShowOthers((v) => !v)}
                    className="flex w-full items-center justify-between text-left text-xs font-semibold uppercase tracking-wide text-slate-500 hover:text-slate-800"
                  >
                    <span>Other Verified Credentials ({data.other_certificates.length})</span>
                    <span>{showOthers ? "Hide" : "Show"}</span>
                  </button>
                  {showOthers && (
                    <div className="mt-2 space-y-3">
                      {data.other_certificates.map((cert) => renderCard(cert, false))}
                    </div>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
