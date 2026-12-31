import { useEffect, useState } from "react";
import { ApiClientError, fetchPublicVerifyProfile } from "../api/client";
import type { PublicVerifyProfileResponse, SkillVerdict } from "../api/types";

function verdictBadge(verdict: SkillVerdict): string {
  switch (verdict) {
    case "PROVEN":
      return "bg-emerald-100 text-emerald-800";
    case "VERIFIED_UNASSESSED":
      return "bg-indigo-100 text-indigo-800";
    case "NEEDS_PRACTICE":
      return "bg-amber-100 text-amber-800";
    default:
      return "bg-slate-100 text-slate-700";
  }
}

export function PublicVerifyView({ shareToken }: { shareToken: string }) {
  const [profile, setProfile] = useState<PublicVerifyProfileResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setNotFound(false);
    fetchPublicVerifyProfile(shareToken)
      .then((data) => {
        if (active) setProfile(data);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiClientError && err.status === 404) {
          setNotFound(true);
        } else {
          setNotFound(true);
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [shareToken]);

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <p className="text-sm text-slate-600">Loading verified candidate profile...</p>
      </div>
    );
  }

  if (notFound || !profile) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
        <div className="max-w-md rounded-xl border border-slate-200 bg-white p-6 text-center shadow-sm">
          <h1 className="text-lg font-semibold text-slate-900">
            Verification Link Unavailable
          </h1>
          <p className="mt-2 text-sm text-slate-600">
            This verification link is invalid or has been revoked by the candidate.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-50 px-4 py-8">
      <div className="mx-auto max-w-4xl space-y-6">
        <header className="rounded-xl border border-emerald-200 bg-white p-6 shadow-sm">
          <span className="inline-flex rounded-full bg-emerald-100 px-3 py-1 text-xs font-semibold text-emerald-800">
            Verified by ProofPath
          </span>
          <h1 className="mt-3 text-2xl font-bold text-slate-900">{profile.candidate_name}</h1>
          <p className="mt-1 text-sm text-slate-600">{profile.college_name}</p>
          <p className="mt-1 text-xs text-slate-400">
            Verified snapshot as of {new Date(profile.verified_as_of).toLocaleString()}
          </p>
        </header>

        <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <h2 className="text-base font-semibold text-slate-900">
            Verified Credentials &amp; AI Proficiency
          </h2>
          <div className="mt-4 space-y-4">
            {profile.credentials.map((cred) => (
              <div
                key={`${cred.file_sha256}-${cred.title}`}
                className="rounded-lg border border-slate-200 p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h3 className="font-semibold text-slate-900">{cred.title}</h3>
                    <p className="text-xs text-slate-500">
                      {cred.issuer_name ?? "Verified Issuer"} · {cred.document_type}
                      {cred.issue_date ? ` · Issued ${cred.issue_date}` : ""}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-medium text-emerald-800">
                      Certificate: {cred.certificate_status}
                    </span>
                    {cred.assessed_proficiency !== null && (
                      <span className="rounded-full bg-indigo-100 px-2.5 py-0.5 text-xs font-semibold text-indigo-800">
                        Assessed: {cred.assessed_proficiency}%
                      </span>
                    )}
                    {cred.assessment_integrity && (
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
                          cred.assessment_integrity === "FLAGGED"
                            ? "bg-amber-100 text-amber-800"
                            : "bg-slate-100 text-slate-700"
                        }`}
                      >
                        Integrity: {cred.assessment_integrity}
                      </span>
                    )}
                  </div>
                </div>

                {cred.skills.length > 0 && (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {cred.skills.map((sk) => (
                      <span
                        key={sk}
                        className="rounded bg-emerald-50 px-2 py-0.5 text-xs text-emerald-800"
                      >
                        {sk}
                      </span>
                    ))}
                  </div>
                )}

                <p className="mt-3 font-mono text-[11px] text-slate-400">
                  SHA-256: {cred.file_sha256.slice(0, 16)}…{cred.file_sha256.slice(-8)}
                </p>
              </div>
            ))}
            {profile.credentials.length === 0 && (
              <p className="text-sm text-slate-500">
                No publicly shareable verified credentials yet.
              </p>
            )}
          </div>
        </section>

        {profile.resume_gap !== null && (
          <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
            <h2 className="text-base font-semibold text-slate-900">
              Resume Claim-vs-Proof Summary
            </h2>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500">
                    <th className="py-2 pr-4">Skill</th>
                    <th className="py-2 pr-4">Verdict</th>
                    <th className="py-2">Assessed Proficiency</th>
                  </tr>
                </thead>
                <tbody>
                  {profile.resume_gap.map((item) => (
                    <tr key={item.skill} className="border-b border-slate-100">
                      <td className="py-2 pr-4 font-medium text-slate-900">{item.skill}</td>
                      <td className="py-2 pr-4">
                        <span
                          className={`rounded-full px-2 py-0.5 text-xs font-medium ${verdictBadge(item.verdict)}`}
                        >
                          {item.verdict}
                        </span>
                      </td>
                      <td className="py-2 text-xs text-slate-700">
                        {item.assessed_proficiency !== null
                          ? `${item.assessed_proficiency}%`
                          : "—"}
                      </td>
                    </tr>
                  ))}
                  {profile.resume_gap.length === 0 && (
                    <tr>
                      <td colSpan={3} className="py-4 text-center text-slate-500">
                        No skills available to compare yet.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
