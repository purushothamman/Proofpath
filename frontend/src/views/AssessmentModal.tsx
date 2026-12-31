import { useEffect, useRef, useState } from "react";
import { ApiClientError } from "../api/client";
import type { AssessmentDetailResponse } from "../api/types";
import { useAuth } from "../auth/AuthContext";

interface AssessmentModalProps {
  assessment: AssessmentDetailResponse;
  onClose: () => void;
  onUpdated: (updated: AssessmentDetailResponse) => void;
}

function difficultyBadge(diff: string): string {
  switch (diff) {
    case "HARD":
      return "bg-red-100 text-red-800";
    case "MEDIUM":
      return "bg-amber-100 text-amber-800";
    default:
      return "bg-emerald-100 text-emerald-800";
  }
}

function levelColor(level: string): string {
  switch (level) {
    case "STRONG":
      return "bg-emerald-500";
    case "MODERATE":
      return "bg-amber-500";
    default:
      return "bg-red-500";
  }
}

export function AssessmentModal({ assessment, onClose, onUpdated }: AssessmentModalProps) {
  const { api } = useAuth();
  const [selectedOpt, setSelectedOpt] = useState<number | null>(null);
  const [answerText, setAnswerText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secondsLeft, setSecondsLeft] = useState(
    assessment.next_question?.time_limit_seconds ?? 60,
  );
  const [localTabs, setLocalTabs] = useState(0);
  const [localPastes, setLocalPastes] = useState(0);
  const startedAtRef = useRef<number>(Date.now());

  const activeQ = assessment.next_question;
  const totalTabs = assessment.tab_switch_count + localTabs;
  const totalPastes = assessment.paste_count + localPastes;
  const flagged = totalTabs > 0 || totalPastes > 0 || assessment.integrity_status === "FLAGGED";

  useEffect(() => {
    if (!activeQ) return;
    setSelectedOpt(null);
    setAnswerText("");
    setSecondsLeft(activeQ.time_limit_seconds);
    startedAtRef.current = Date.now();
  }, [activeQ?.question_id, activeQ?.time_limit_seconds]);

  useEffect(() => {
    if (assessment.status !== "IN_PROGRESS" || !activeQ) return;
    const timer = window.setInterval(() => {
      setSecondsLeft((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [assessment.status, activeQ?.question_id]);

  useEffect(() => {
    if (assessment.status !== "IN_PROGRESS") return;
    function onVis() {
      if (document.hidden) setLocalTabs((c) => c + 1);
    }
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, [assessment.status]);

  async function handleSubmit() {
    if (!activeQ) return;
    const isTroubleshooting = activeQ.pool_role === "TROUBLESHOOTING";
    if (!isTroubleshooting && selectedOpt === null) return;
    setError(null);
    setSubmitting(true);
    const spent = Math.max(0, Math.round((Date.now() - startedAtRef.current) / 1000));
    try {
      const updated = await api.submitAssessmentAnswer(assessment.assessment_id, {
        question_id: activeQ.question_id,
        selected_option_index: isTroubleshooting ? null : selectedOpt,
        answer_text: isTroubleshooting ? answerText.trim() : null,
        time_spent_seconds: spent,
        tab_switch_count: localTabs,
        paste_count: localPastes,
      });
      setLocalTabs(0);
      setLocalPastes(0);
      onUpdated(updated);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(`${err.code}: ${err.message}`);
      } else {
        setError("Failed to submit answer.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="AI Skill Assessment"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
    >
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-xl bg-white p-6 shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 pb-3">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">{assessment.certificate_title}</h2>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-700">
                Certificate: {assessment.certificate_verification_level ?? "VERIFIED"}
              </span>
              <span
                className={`rounded-full px-2 py-0.5 font-medium ${
                  flagged ? "bg-amber-100 text-amber-800" : "bg-emerald-50 text-emerald-700"
                }`}
              >
                Integrity: {flagged ? "Flagged" : "Clean"}
                {flagged ? ` (${totalTabs} tab / ${totalPastes} paste)` : ""}
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Close
          </button>
        </div>

        {error && (
          <div role="alert" className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            {error}
          </div>
        )}

        {assessment.status === "IN_PROGRESS" && activeQ && (
          <div className="mt-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-slate-900">
                  Question {activeQ.question_number} / {activeQ.total_questions}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-xs font-medium ${difficultyBadge(activeQ.difficulty)}`}
                >
                  {activeQ.difficulty}
                </span>
                <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs text-indigo-700">
                  {activeQ.skill_tag}
                </span>
              </div>
              <span
                className={`font-mono text-sm font-semibold ${
                  secondsLeft <= 10 ? "text-red-600" : "text-slate-700"
                }`}
              >
                {secondsLeft}s left
              </span>
            </div>

            <p className="text-sm font-medium text-slate-900">{activeQ.prompt}</p>

            {activeQ.code_snippet && (
              <pre className="overflow-x-auto rounded-lg bg-slate-900 p-3 text-xs text-slate-100">
                <code>{activeQ.code_snippet}</code>
              </pre>
            )}

            {activeQ.pool_role !== "TROUBLESHOOTING" ? (
              <div className="space-y-2">
                {activeQ.options.map((opt, idx) => (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => setSelectedOpt(idx)}
                    className={`w-full rounded-lg border px-3 py-2 text-left text-sm transition ${
                      selectedOpt === idx
                        ? "border-indigo-600 bg-indigo-50 font-medium text-indigo-900"
                        : "border-slate-200 bg-white text-slate-800 hover:bg-slate-50"
                    }`}
                  >
                    {opt}
                  </button>
                ))}
              </div>
            ) : (
              <div>
                <label htmlFor="troubleshoot_ans" className="block text-xs font-medium text-slate-600">
                  Troubleshooting Response
                </label>
                <textarea
                  id="troubleshoot_ans"
                  rows={5}
                  value={answerText}
                  onPaste={() => setLocalPastes((c) => c + 1)}
                  onChange={(e) => setAnswerText(e.target.value)}
                  placeholder="Describe root-cause checks, diagnostic steps, and your fix..."
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>
            )}

            <div className="flex justify-end">
              <button
                type="button"
                disabled={
                  submitting ||
                  (activeQ.pool_role !== "TROUBLESHOOTING" && selectedOpt === null)
                }
                onClick={() => void handleSubmit()}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {submitting
                  ? "Grading..."
                  : activeQ.question_number === activeQ.total_questions
                    ? "Submit & View Report"
                    : "Submit Answer"}
              </button>
            </div>
          </div>
        )}

        {assessment.status === "COMPLETED" && (
          <div className="mt-4 space-y-5">
            <div className="flex items-center justify-between rounded-lg bg-slate-50 p-4">
              <div>
                <p className="text-xs uppercase tracking-wide text-slate-500">
                  Demonstrated Proficiency
                </p>
                <p className="text-3xl font-bold text-slate-900">
                  {assessment.overall_proficiency ?? 0}%
                </p>
              </div>
              <span
                className={`rounded-full px-3 py-1 text-xs font-semibold ${
                  (assessment.overall_proficiency ?? 0) >= 75
                    ? "bg-emerald-100 text-emerald-800"
                    : (assessment.overall_proficiency ?? 0) >= 50
                      ? "bg-amber-100 text-amber-800"
                      : "bg-red-100 text-red-800"
                }`}
              >
                {(assessment.overall_proficiency ?? 0) >= 75
                  ? "STRONG"
                  : (assessment.overall_proficiency ?? 0) >= 50
                    ? "MODERATE"
                    : "NEEDS_IMPROVEMENT"}
              </span>
            </div>

            <div>
              <h3 className="text-sm font-semibold text-slate-900">Per-Skill Breakdown</h3>
              <div className="mt-2 space-y-2.5">
                {assessment.skill_scores.map((sk) => (
                  <div key={sk.skill}>
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium text-slate-800">{sk.skill}</span>
                      <span className="text-slate-600">
                        {sk.assessed_proficiency}% · {sk.level}
                      </span>
                    </div>
                    <div className="mt-1 h-2 w-full rounded-full bg-slate-200">
                      <div
                        className={`h-2 rounded-full ${levelColor(sk.level)}`}
                        style={{ width: `${Math.min(100, Math.max(0, sk.assessed_proficiency))}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {assessment.weak_skills.length > 0 && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                <span className="font-semibold">Weak Skills to Practice: </span>
                {assessment.weak_skills.join(", ")}
              </div>
            )}

            {assessment.question_reviews
              .filter((r) => r.pool_role === "TROUBLESHOOTING")
              .map((r) => (
                <div key={r.question_number} className="rounded-lg border border-slate-200 p-3 text-xs">
                  <div className="flex items-center justify-between font-semibold text-slate-800">
                    <span>Q{r.question_number} Troubleshooting ({r.skill_tag})</span>
                    <span>{r.score}%</span>
                  </div>
                  {r.feedback && <p className="mt-1 text-slate-600">{r.feedback}</p>}
                </div>
              ))}
          </div>
        )}
      </div>
    </div>
  );
}
