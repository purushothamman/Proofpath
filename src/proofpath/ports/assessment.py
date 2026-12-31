"""Port for AI skill assessment question-bank generation and open-ended grading."""

from __future__ import annotations

from typing import Protocol

from proofpath.contracts.assessments import LlmAssessmentBank, LlmTroubleshootingGrade


class AssessmentGeneratorError(Exception):
    """Raised when the upstream LLM assessment generator fails or returns invalid JSON."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AssessmentGenerator(Protocol):
    async def generate_bank(
        self,
        *,
        certificate_title: str,
        document_type: str,
        skills: list[str],
    ) -> LlmAssessmentBank:
        """Generate 6 adaptive MCQs (2 EASY, 2 MEDIUM, 2 HARD), 1 Spot-the-Flaw, 1 Troubleshoot."""
        ...

    async def grade_troubleshooting(
        self,
        *,
        skill_tag: str,
        prompt: str,
        code_snippet: str | None,
        rubric: str,
        student_answer: str,
    ) -> LlmTroubleshootingGrade:
        """Grade a short-answer troubleshooting response against the rubric (0..100)."""
        ...
