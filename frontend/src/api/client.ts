import type {
  AdminCreateUserRequest,
  AdminPatchUserRequest,
  AssessmentAnalyticsSummaryResponse,
  AssessmentDetailResponse,
  AssessmentListResponse,
  AuditLogListResponse,
  BulkReplayResponse,
  CredentialListResponse,
  CredentialType,
  DocumentBucket,
  DocumentType,
  ErrorEnvelope,
  FairnessResponse,
  JobDetail,
  JobListResponse,
  JobStatus,
  ManualReviewRequest,
  ManualReviewResponse,
  MeResponse,
  NaacNirfResponse,
  PolicyResponse,
  PreviewUrlResponse,
  PublicVerifyProfileResponse,
  ReplayAcceptedResponse,
  ShareLinkResponse,
  ShareLinkUpsertRequest,
  ShortlistResponse,
  SkillGapResponse,
  StudentEvidenceResponse,
  StudentSkillProfileResponse,
  SubmissionAcceptedResponse,
  SubmitAnswerRequest,
  TenantPolicy,
  TokenRequest,
  TokenResponse,
  UserAdminView,
  UserListResponse,
  VerificationLevel,
} from "./types";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    requestId = "",
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

function toQueryString(params: Record<string, string | number | boolean | undefined | null>): string {
  const qs = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val !== undefined && val !== null && val !== "") {
      qs.set(key, String(val));
    }
  }
  const str = qs.toString();
  return str ? `?${str}` : "";
}

async function parseError(resp: Response): Promise<ApiClientError> {
  try {
    const body = (await resp.json()) as Partial<ErrorEnvelope>;
    if (body.error) {
      return new ApiClientError(
        resp.status,
        body.error.code,
        body.error.message,
        body.error.request_id,
        body.error.details ?? {},
      );
    }
  } catch {
    // Non-JSON error body
  }
  return new ApiClientError(resp.status, "HTTP_ERROR", `Request failed (${resp.status})`);
}

export interface ApiClient {
  login(req: TokenRequest): Promise<TokenResponse>;
  getMe(tokenOverride?: string): Promise<MeResponse>;
  submitCredential(
    file: File,
    hint?: CredentialType | null,
    idempotencyKey?: string,
  ): Promise<SubmissionAcceptedResponse>;
  listJobs(params?: {
    status?: JobStatus[];
    verification_level?: VerificationLevel;
    document_bucket?: DocumentBucket;
    document_type?: DocumentType;
    limit?: number;
    cursor?: string;
  }): Promise<JobListResponse>;
  getJob(jobId: string): Promise<JobDetail>;
  getPreviewUrl(jobId: string): Promise<PreviewUrlResponse>;
  listCredentials(params?: {
    document_bucket?: DocumentBucket;
    verification_level?: VerificationLevel;
    limit?: number;
    cursor?: string;
  }): Promise<CredentialListResponse>;
  replayJob(jobId: string, reason: string): Promise<ReplayAcceptedResponse>;
  bulkReplayJobs(jobIds: string[], reason: string): Promise<BulkReplayResponse>;
  reviewJob(jobId: string, payload: ManualReviewRequest): Promise<ManualReviewResponse>;
  getShortlists(params: {
    skills: string;
    match?: "all" | "any";
    department?: string;
    graduation_year?: number;
    min_evidence?: number;
    eligible_only?: boolean;
    limit?: number;
    offset?: number;
  }): Promise<ShortlistResponse>;
  getStudentEvidence(studentId: string, skills?: string): Promise<StudentEvidenceResponse>;
  getSkillGap(params?: {
    graduation_year?: number;
    department?: string;
    skill_category?: string;
    min_demand_weight?: number;
    limit?: number;
    offset?: number;
  }): Promise<SkillGapResponse>;
  getFairness(params?: {
    graduation_year?: number;
    audit_dimension?: "GENDER" | "SOCIAL_CATEGORY" | "DEPARTMENT" | "DOCUMENT_TYPE";
    flagged_only?: boolean;
  }): Promise<FairnessResponse>;
  getNaacNirfSummary(params: {
    academic_year: string;
    department?: string;
  }): Promise<NaacNirfResponse>;
  downloadNaacNirfCsv(params: {
    academic_year: string;
    department?: string;
  }): Promise<{ blob: Blob; filename: string }>;
  listUsers(params?: { q?: string; limit?: number; cursor?: string }): Promise<UserListResponse>;
  createUser(payload: AdminCreateUserRequest): Promise<UserAdminView>;
  patchUser(userId: string, payload: AdminPatchUserRequest): Promise<UserAdminView>;
  getPolicy(): Promise<PolicyResponse>;
  updatePolicy(policy: TenantPolicy): Promise<PolicyResponse>;
  listAuditLogs(params?: {
    action?: string;
    job_id?: string;
    limit?: number;
    cursor?: string;
  }): Promise<AuditLogListResponse>;
  startAssessment(jobId: string): Promise<AssessmentDetailResponse>;
  getAssessment(assessmentId: string): Promise<AssessmentDetailResponse>;
  submitAssessmentAnswer(
    assessmentId: string,
    payload: SubmitAnswerRequest,
  ): Promise<AssessmentDetailResponse>;
  listAssessments(): Promise<AssessmentListResponse>;
  getAssessmentSummary(): Promise<AssessmentAnalyticsSummaryResponse>;
  getMySkillProfile(): Promise<StudentSkillProfileResponse>;
  getMyShareLink(): Promise<ShareLinkResponse | null>;
  upsertMyShareLink(payload: ShareLinkUpsertRequest): Promise<ShareLinkResponse>;
  revokeMyShareLink(): Promise<void>;
}

const API_BASE = (
  (import.meta as unknown as { env?: { VITE_API_BASE_URL?: string } }).env?.VITE_API_BASE_URL ?? ""
).replace(/\/+$/, "");

export async function fetchPublicVerifyProfile(
  shareToken: string,
): Promise<PublicVerifyProfileResponse> {
  const resp = await fetch(`${API_BASE}/v1/public/verify/${encodeURIComponent(shareToken)}`);
  if (!resp.ok) {
    throw await parseError(resp);
  }
  return (await resp.json()) as PublicVerifyProfileResponse;
}

export function createApiClient(
  getToken: () => string | null,
  onUnauthorized: () => void,
): ApiClient {
  async function request(
    path: string,
    init: RequestInit = {},
    tokenOverride?: string,
  ): Promise<Response> {
    const headers = new Headers(init.headers);
    const token = tokenOverride ?? getToken();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
    if (resp.status === 401 && !path.startsWith("/v1/auth/token")) {
      onUnauthorized();
    }
    if (!resp.ok) {
      throw await parseError(resp);
    }
    return resp;
  }

  async function requestJson<T>(
    path: string,
    init: RequestInit = {},
    tokenOverride?: string,
  ): Promise<T> {
    const resp = await request(path, init, tokenOverride);
    return (await resp.json()) as T;
  }

  return {
    login(req) {
      return requestJson<TokenResponse>("/v1/auth/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(req),
      });
    },
    getMe(tokenOverride) {
      return requestJson<MeResponse>("/v1/me", {}, tokenOverride);
    },
    submitCredential(file, hint, idempotencyKey) {
      const form = new FormData();
      form.append("file", file);
      if (hint) {
        form.append("document_type_hint", hint);
      }
      const headers: Record<string, string> = {};
      if (idempotencyKey) {
        headers["Idempotency-Key"] = idempotencyKey;
      }
      return requestJson<SubmissionAcceptedResponse>("/v1/submissions", {
        method: "POST",
        headers,
        body: form,
      });
    },
    listJobs(params = {}) {
      const qs = new URLSearchParams();
      for (const s of params.status ?? []) {
        qs.append("status", s);
      }
      if (params.verification_level) qs.set("verification_level", params.verification_level);
      if (params.document_bucket) qs.set("document_bucket", params.document_bucket);
      if (params.document_type) qs.set("document_type", params.document_type);
      if (params.limit) qs.set("limit", String(params.limit));
      if (params.cursor) qs.set("cursor", params.cursor);
      const q = qs.toString();
      return requestJson<JobListResponse>(`/v1/jobs${q ? `?${q}` : ""}`);
    },
    getJob(jobId) {
      return requestJson<JobDetail>(`/v1/jobs/${jobId}`);
    },
    getPreviewUrl(jobId) {
      return requestJson<PreviewUrlResponse>(`/v1/jobs/${jobId}/preview-url`);
    },
    listCredentials(params = {}) {
      return requestJson<CredentialListResponse>(`/v1/credentials${toQueryString(params)}`);
    },
    replayJob(jobId, reason) {
      return requestJson<ReplayAcceptedResponse>(`/v1/jobs/${jobId}/replay`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason }),
      });
    },
    bulkReplayJobs(jobIds, reason) {
      return requestJson<BulkReplayResponse>("/v1/jobs:bulk-replay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_ids: jobIds, reason }),
      });
    },
    reviewJob(jobId, payload) {
      return requestJson<ManualReviewResponse>(`/v1/admin/jobs/${jobId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    getShortlists(params) {
      return requestJson<ShortlistResponse>(`/v1/analytics/shortlists${toQueryString(params)}`);
    },
    getStudentEvidence(studentId, skills) {
      return requestJson<StudentEvidenceResponse>(
        `/v1/analytics/students/${studentId}/evidence${toQueryString({ skills })}`,
      );
    },
    getSkillGap(params = {}) {
      return requestJson<SkillGapResponse>(`/v1/analytics/skill-gap${toQueryString(params)}`);
    },
    getFairness(params = {}) {
      return requestJson<FairnessResponse>(`/v1/analytics/fairness${toQueryString(params)}`);
    },
    getNaacNirfSummary(params) {
      return requestJson<NaacNirfResponse>(
        `/v1/analytics/naac-nirf-summary${toQueryString({ ...params, format: "json" })}`,
      );
    },
    async downloadNaacNirfCsv(params) {
      const resp = await request(
        `/v1/analytics/naac-nirf-summary${toQueryString({ ...params, format: "csv" })}`,
      );
      const cd = resp.headers.get("content-disposition") ?? "";
      const match = /filename="([^"]+)"/.exec(cd);
      const filename = match?.[1] ?? `proofpath_naac_nirf_${params.academic_year}.csv`;
      const blob = await resp.blob();
      return { blob, filename };
    },
    listUsers(params = {}) {
      return requestJson<UserListResponse>(`/v1/admin/users${toQueryString(params)}`);
    },
    createUser(payload) {
      return requestJson<UserAdminView>("/v1/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    patchUser(userId, payload) {
      return requestJson<UserAdminView>(`/v1/admin/users/${userId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    getPolicy() {
      return requestJson<PolicyResponse>("/v1/admin/policy");
    },
    updatePolicy(policy) {
      return requestJson<PolicyResponse>("/v1/admin/policy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(policy),
      });
    },
    listAuditLogs(params = {}) {
      return requestJson<AuditLogListResponse>(`/v1/admin/audit-logs${toQueryString(params)}`);
    },
    startAssessment(jobId) {
      return requestJson<AssessmentDetailResponse>("/v1/assessments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId }),
      });
    },
    getAssessment(assessmentId) {
      return requestJson<AssessmentDetailResponse>(`/v1/assessments/${assessmentId}`);
    },
    submitAssessmentAnswer(assessmentId, payload) {
      return requestJson<AssessmentDetailResponse>(`/v1/assessments/${assessmentId}/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    listAssessments() {
      return requestJson<AssessmentListResponse>("/v1/assessments");
    },
    getAssessmentSummary() {
      return requestJson<AssessmentAnalyticsSummaryResponse>("/v1/assessments/summary");
    },
    getMySkillProfile() {
      return requestJson<StudentSkillProfileResponse>("/v1/students/me/skill-profile");
    },
    getMyShareLink() {
      return requestJson<ShareLinkResponse | null>("/v1/students/me/share-link");
    },
    upsertMyShareLink(payload) {
      return requestJson<ShareLinkResponse>("/v1/students/me/share-link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },
    async revokeMyShareLink() {
      await request("/v1/students/me/share-link", { method: "DELETE" });
    },
  };
}
