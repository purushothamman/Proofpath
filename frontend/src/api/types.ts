export type Role = "student" | "placement_officer" | "admin";

export type JobStatus =
  | "QUEUED"
  | "PROCESSING"
  | "COMPLETED"
  | "DUPLICATE_SKIPPED"
  | "DEAD_LETTER"
  | "REJECTED";

export type DocumentType =
  | "COURSE_CERTIFICATE"
  | "HACKATHON_CERTIFICATE"
  | "INTERNSHIP_COMPLETION"
  | "RESUME"
  | "INTERNSHIP_OFFER"
  | "OTHER";

export type DocumentBucket =
  | "VERIFIED_CREDENTIAL"
  | "CAREER_PROFILE"
  | "PLACEMENT_RECORD"
  | "REJECTED";

export type CredentialType =
  | "INTERNSHIP_CERTIFICATE"
  | "COMPETITION_AWARD"
  | "COURSE_CERTIFICATION"
  | "ACADEMIC_TRANSCRIPT"
  | "RESUME"
  | "OTHER";

export type VerificationLevel =
  | "AUTO_VERIFIED"
  | "MANUALLY_VERIFIED"
  | "MANUAL_REVIEW"
  | "NEEDS_REVIEW"
  | "CLAIMED_ONLY"
  | "SELF_DECLARED"
  | "OFFER_RECORDED";

export type MimeType = "application/pdf" | "image/png" | "image/jpeg";

export type ProgramType =
  | "BTECH"
  | "BE"
  | "MTECH"
  | "ME"
  | "BSC"
  | "MSC"
  | "BCA"
  | "MCA"
  | "BBA"
  | "MBA"
  | "BCOM"
  | "MCOM"
  | "BA"
  | "MA"
  | "PHD"
  | "DIPLOMA"
  | "OTHER";

export type Gender = "FEMALE" | "MALE" | "NON_BINARY" | "UNDISCLOSED";
export type SocialCategory = "GEN" | "EWS" | "OBC" | "SC" | "ST" | "UNDISCLOSED";

export interface ErrorBody {
  code: string;
  message: string;
  request_id: string;
  details: Record<string, unknown>;
}

export interface ErrorEnvelope {
  error: ErrorBody;
}

export interface TokenRequest {
  tenant_slug: string;
  email: string;
  password: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: {
    user_id: string;
    tenant_id: string;
    role: Role;
    full_name: string;
  };
}

export interface StudentProfilePublic {
  roll_number: string;
  department: string;
  program: ProgramType;
  admission_year: number | null;
  graduation_year: number;
  cohort_code: string | null;
}

export interface MeResponse {
  user_id: string;
  tenant_id: string;
  tenant_slug: string;
  tenant_name: string;
  role: Role;
  full_name: string;
  email: string;
  student_profile: StudentProfilePublic | null;
}

export interface SubmissionAcceptedResponse {
  job_id: string;
  status: JobStatus;
  status_url: string;
  sha256: string;
  created_at: string;
}

export interface StudentRef {
  user_id: string;
  full_name: string | null;
  roll_number: string | null;
}

export interface JobError {
  code: string;
  retryable: boolean;
  message: string;
  raw: string | null;
}

export interface JobSummary {
  job_id: string;
  status: JobStatus;
  submitted_by: StudentRef;
  original_filename: string;
  document_type_hint: CredentialType | null;
  document_type?: DocumentType | null;
  document_bucket?: DocumentBucket | null;
  risk_flags?: string[];
  shareable_with_recruiters?: boolean;
  verification_level: VerificationLevel | null;
  error_code: string | null;
  error_retryable: boolean | null;
  attempt_count: number;
  replay_count: number;
  created_at: string;
  terminal_at: string | null;
}

export interface JobListResponse {
  items: JobSummary[];
  next_cursor: string | null;
}

export interface JobDetail {
  job_id: string;
  status: JobStatus;
  status_detail: string;
  submitted_by: StudentRef;
  document_type_hint: CredentialType | null;
  document_type?: DocumentType | null;
  document_bucket?: DocumentBucket | null;
  risk_flags?: string[];
  shareable_with_recruiters?: boolean;
  original_filename: string;
  mime_type: MimeType;
  file_size_bytes: number;
  sha256: string;
  page_count: number | null;
  attempt_count: number;
  replay_count: number;
  canonical_job_id: string | null;
  is_cross_student_duplicate: boolean | null;
  verification_level: VerificationLevel | null;
  extracted_data: Record<string, unknown> | null;
  error: JobError | null;
  created_at: string;
  updated_at: string;
  processing_started_at: string | null;
  terminal_at: string | null;
  links: Record<string, string>;
}

export interface PreviewUrlResponse {
  url: string;
  expires_at: string;
}

export interface CredentialSkillView {
  name: string;
  name_normalized: string;
  confidence: number;
}

export interface ScoreView {
  score_type: string;
  value_text: string;
  numeric_value: string | number | null;
  scale_max: string | number | null;
}

export interface CredentialItem {
  job_id: string;
  student: StudentRef;
  credential_type: CredentialType;
  document_type?: DocumentType | null;
  document_bucket?: DocumentBucket | null;
  risk_flags?: string[];
  shareable_with_recruiters?: boolean;
  title: string;
  issuer_name: string | null;
  issue_date: string | null;
  start_date: string | null;
  end_date: string | null;
  skills: CredentialSkillView[];
  scores: ScoreView[];
  verification_level: VerificationLevel;
  holder_name_match: string;
  warnings: string[];
  verified_at: string;
}

export interface CredentialListResponse {
  items: CredentialItem[];
  next_cursor: string | null;
}

export interface ReplayAcceptedResponse {
  job_id: string;
  status: JobStatus;
  replay_count: number;
  status_url: string;
}

export interface BulkReplayItemResult {
  job_id: string;
  outcome: "REPLAYED" | "REJECTED";
  replay_count: number | null;
  error_code: string | null;
}

export interface BulkReplayResponse {
  results: BulkReplayItemResult[];
}

export interface ManualReviewRequest {
  decision: "APPROVE" | "REJECT";
  note?: string | null;
}

export interface ManualReviewResponse {
  job_id: string;
  status: JobStatus;
  verification_level: VerificationLevel | null;
  shareable_with_recruiters: boolean;
  decision: "APPROVE" | "REJECT";
  note: string | null;
}

export interface MatchedSkillView {
  skill: string;
  evidence_count: number;
  max_confidence: number;
  latest_evidence_date: string | null;
  evidence_job_ids: string[];
}

export interface ShortlistStudentItem {
  student_id: string;
  roll_number: string;
  full_name: string;
  department: string;
  program: string;
  graduation_year: number;
  matched_skills: MatchedSkillView[];
  student_verified_skill_count: number;
  student_verified_credential_count: number;
  shortlist_eligible: boolean;
}

export interface ShortlistResponse {
  data_freshness: string | null;
  resolved_skills: string[];
  uncurated_skills: string[];
  total: number;
  items: ShortlistStudentItem[];
}

export interface SkillGapCell {
  department: string;
  graduation_year: number;
  canonical_skill: string;
  skill_category: string;
  cohort_size: number;
  students_with_skill: number;
  coverage_ratio: number;
  demand_weight: number;
  gap_score: number;
  gap_band: string;
}

export interface SkillGapResponse {
  data_freshness: string | null;
  total: number;
  cells: SkillGapCell[];
}

export interface FairnessAuditRow {
  graduation_year: number;
  audit_dimension: string;
  metric_name: string;
  group_value: string;
  group_student_count: number;
  numerator: number | null;
  denominator: number | null;
  rate: number | null;
  reference_group_value: string | null;
  reference_rate: number | null;
  disparate_impact_ratio: number | null;
  parity_flag: string;
  is_suppressed: boolean;
}

export interface FairnessResponse {
  data_freshness: string | null;
  min_group_size: number;
  dir_threshold: number;
  rows: FairnessAuditRow[];
}

export interface NaacNirfMetricRow {
  department: string;
  metric_code: string;
  metric_label: string;
  naac_reference: string | null;
  nirf_reference: string | null;
  unit: string;
  numerator: number | null;
  denominator: number | null;
  metric_value: number | null;
  evidence_job_count: number;
}

export interface NaacNirfResponse {
  data_freshness: string | null;
  tenant_name: string;
  aishe_code: string | null;
  academic_year: string;
  rows: NaacNirfMetricRow[];
}

export interface StudentProfileAdminInput {
  roll_number: string;
  department: string;
  program: ProgramType;
  admission_year?: number | null;
  graduation_year: number;
  cohort_code?: string | null;
  gender?: Gender | null;
  social_category?: SocialCategory | null;
}

export interface StudentProfileAdminView {
  roll_number: string;
  department: string;
  program: ProgramType;
  admission_year: number | null;
  graduation_year: number;
  cohort_code: string | null;
  gender: Gender | null;
  social_category: SocialCategory | null;
}

export interface UserAdminView {
  user_id: string;
  tenant_id: string;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string;
  updated_at: string;
  student_profile: StudentProfileAdminView | null;
}

export interface UserListResponse {
  items: UserAdminView[];
  next_cursor: string | null;
}

export interface AdminCreateUserRequest {
  email: string;
  full_name: string;
  role: Role;
  initial_password: string;
  student_profile: StudentProfileAdminInput | null;
}

export interface AdminPatchUserRequest {
  full_name?: string;
  role?: Role;
  is_active?: boolean;
  student_profile?: StudentProfileAdminInput;
  reset_password?: string;
}

export interface TenantPolicy {
  max_file_size_bytes: number;
  allowed_mime_types: MimeType[];
  max_pdf_pages: number;
  daily_upload_limit_per_student: number;
  auto_verify_min_confidence: number;
  signed_url_ttl_seconds: number;
  max_replays_per_job: number;
}

export interface PolicyResponse {
  effective: TenantPolicy;
  overrides: Record<string, unknown>;
  platform_caps: Record<string, number>;
}

export interface AuditLogItem {
  audit_id: number;
  occurred_at: string;
  actor_user_id: string | null;
  actor_role: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  job_id: string | null;
  request_id: string | null;
  ip_address: string | null;
  details: Record<string, unknown>;
}

export interface AuditLogListResponse {
  items: AuditLogItem[];
  next_cursor: string | null;
}

// --- Phase 2: AI Skill Assessments & Claim-vs-Proof ---

export type AssessmentStatus = "IN_PROGRESS" | "COMPLETED";
export type IntegrityStatus = "CLEAN" | "FLAGGED";
export type QuestionPoolRole = "ADAPTIVE_MCQ" | "SPOT_THE_FLAW" | "TROUBLESHOOTING";
export type QuestionDifficulty = "EASY" | "MEDIUM" | "HARD";
export type ProficiencyBand = "STRONG" | "MODERATE" | "NEEDS_IMPROVEMENT";
export type SkillVerdict =
  | "PROVEN"
  | "VERIFIED_UNASSESSED"
  | "NEEDS_PRACTICE"
  | "UNVERIFIED_CLAIM";

export interface SubmitAnswerRequest {
  question_id: string;
  selected_option_index?: number | null;
  answer_text?: string | null;
  time_spent_seconds: number;
  tab_switch_count: number;
  paste_count: number;
}

export interface StudentQuestionView {
  question_id: string;
  question_number: number;
  total_questions: number;
  pool_role: QuestionPoolRole;
  difficulty: QuestionDifficulty;
  skill_tag: string;
  prompt: string;
  code_snippet: string | null;
  options: string[];
  time_limit_seconds: number;
}

export interface GradedQuestionReview {
  question_number: number;
  pool_role: QuestionPoolRole;
  difficulty: QuestionDifficulty;
  skill_tag: string;
  prompt: string;
  student_answer: string | null;
  is_correct: boolean | null;
  score: number;
  explanation: string | null;
  feedback: string | null;
  time_spent_seconds: number | null;
}

export interface SkillProficiencyItem {
  skill: string;
  certificate_evidence: boolean;
  assessed_proficiency: number;
  level: ProficiencyBand;
}

export interface AssessmentDetailResponse {
  assessment_id: string;
  job_id: string;
  certificate_title: string;
  certificate_verification_level: VerificationLevel | null;
  status: AssessmentStatus;
  current_question_number: number;
  total_questions: number;
  next_question: StudentQuestionView | null;
  overall_proficiency: number | null;
  skill_scores: SkillProficiencyItem[];
  weak_skills: string[];
  tab_switch_count: number;
  paste_count: number;
  integrity_status: IntegrityStatus;
  started_at: string;
  completed_at: string | null;
  question_reviews: GradedQuestionReview[];
}

export interface AssessmentSummaryItem {
  assessment_id: string;
  job_id: string;
  student: StudentRef;
  certificate_title: string;
  certificate_verification_level: VerificationLevel | null;
  status: AssessmentStatus;
  overall_proficiency: number | null;
  weak_skills: string[];
  tab_switch_count: number;
  paste_count: number;
  integrity_status: IntegrityStatus;
  started_at: string;
  completed_at: string | null;
}

export interface AssessmentListResponse {
  items: AssessmentSummaryItem[];
}

export interface WeakSkillAggregate {
  skill: string;
  student_count: number;
  avg_proficiency: number;
}

export interface AssessmentAnalyticsSummaryResponse {
  total_completed: number;
  flagged_count: number;
  avg_proficiency: number | null;
  weak_skills: WeakSkillAggregate[];
  recent_assessments: AssessmentSummaryItem[];
}

export interface SkillGapProfileItem {
  skill: string;
  name_normalized: string;
  verdict: SkillVerdict;
  certificate_verified: boolean;
  certificate_statuses: string[];
  assessed_proficiency: number | null;
  assessment_level: ProficiencyBand | null;
  claimed_on_resume: boolean;
}

export interface StudentSkillProfileResponse {
  student_id: string;
  full_name: string;
  total_skills: number;
  proven_count: number;
  verified_unassessed_count: number;
  needs_practice_count: number;
  unverified_claim_count: number;
  items: SkillGapProfileItem[];
}

// --- Phase 3A: Public Recruiter Verify Link ---

export interface ShareLinkUpsertRequest {
  include_resume_gap: boolean;
  rotate?: boolean;
}

export interface ShareLinkResponse {
  share_token: string;
  is_active: boolean;
  include_resume_gap: boolean;
  view_count: number;
  created_at: string;
}

export interface PublicVerifiedCredentialItem {
  title: string;
  document_type: DocumentType;
  issuer_name: string | null;
  issue_date: string | null;
  certificate_status: string;
  skills: string[];
  file_sha256: string;
  assessed_proficiency: number | null;
  assessment_integrity: IntegrityStatus | null;
}

export interface PublicSkillGapItem {
  skill: string;
  verdict: SkillVerdict;
  assessed_proficiency: number | null;
}

export interface PublicVerifyProfileResponse {
  candidate_name: string;
  college_name: string;
  verified_as_of: string;
  credentials: PublicVerifiedCredentialItem[];
  resume_gap: PublicSkillGapItem[] | null;
}

export interface CertificateAssessmentBadge {
  overall_proficiency: number | null;
  integrity_status: IntegrityStatus;
  completed_at: string | null;
}

export interface StudentEvidenceCertificate {
  job_id: string;
  filename: string;
  credential_title: string;
  issuer: string | null;
  document_type: DocumentType | null;
  verification_level: VerificationLevel;
  skills: string[];
  matched_skills: string[];
  created_at: string;
  file_sha256: string;
  latest_assessment: CertificateAssessmentBadge | null;
}

export interface StudentEvidenceResponse {
  student_id: string;
  full_name: string;
  roll_number: string;
  department: string;
  graduation_year: number;
  total_verified_certificates: number;
  searched_skills: string[];
  matched_certificates: StudentEvidenceCertificate[];
  other_certificates: StudentEvidenceCertificate[];
}
