// 由 `/openapi.json` 手工整理；仅供编辑器提示，不参与运行/构建。
// 改后端契约时同步更新（decisions/0087）。前端运行时零引用。

export type ErrorCode =
  | "bad_request"
  | "validation_error"
  | "unauthorized"
  | "forbidden"
  | "not_found"
  | "method_not_allowed"
  | "unsupported_media_type"
  | "payload_too_large"
  | "rate_limited"
  | "csrf_rejected"
  | "wrong_host"
  | "auth_failed"
  | "not_bound"
  | "not_configured"
  | "not_saved"
  | "need_calibre_login"
  | "need_user_identity"
  | "emby_not_bound"
  | "mcp_disabled"
  | "ask_disabled"
  | "agent_off"
  | "unknown_agent"
  | "empty"
  | "bad_url"
  | "summary_failed"
  | "upstream_failed"
  | "storage_busy"
  | "storage_unavailable"
  | "failed"
  | "internal_error";

export interface ErrorBody {
  code: ErrorCode;
  message: string;
}

export interface ErrorEnvelope {
  ok: false;
  error: ErrorBody;
  request_id: string;
}

export interface OkResponse {
  ok: true;
}

export interface LoginRequest {
  name: string;
  password: string;
}

export interface BookmarkCreate {
  name: string;
  url: string;
  desc?: string;
}

export interface BookmarkUpdate {
  name?: string;
  url?: string;
  desc?: string;
}

export interface PagePublish {
  title?: string;
  slug?: string;
  html?: string;
  public?: boolean;
}

export interface AskRequest {
  text?: string;
  engine?: "auto" | "deck" | "agent";
}

export interface BindingCreate {
  username: string;
  password: string;
}

export interface PlayerPositionUpdate {
  src?: string;
  ref?: string;
  ep?: string;
  position?: number | string;
  duration?: number | string;
  title?: string;
  sub?: string;
  done?: boolean | string;
}

export interface MusicFavoriteUpdate {
  ref: string;
  on?: boolean;
  image?: string;
  title?: string;
  sub?: string;
  dur?: number;
  is_album?: boolean;
}

export interface VaultStatus {
  username: string;
}

export interface User {
  id: string;
  name: string;
  role: "admin" | "member" | string;
  bindings?: Record<string, string>;
  vault?: Record<string, boolean>;
  [key: string]: unknown;
}

export interface MeUser extends Omit<User, "vault"> {
  vault?: Record<string, VaultStatus | null>;
}

export interface ServiceCard {
  id: string;
  name: string;
  desc?: string;
  url?: string;
  group?: string;
  mono?: string;
  color?: string;
  up?: boolean | null;
  external?: boolean;
}

export interface Visibility {
  modules?: string[];
  services?: string[] | null;
  ext?: string[] | null;
  modules_rev?: number;
}

export interface MyLink {
  id?: string;
  name?: string;
  url?: string;
}

export interface BookmarkItem {
  id: string;
  name: string;
  url: string;
  desc?: string;
  builtin?: boolean;
  created?: number;
  updated?: number;
  mono?: string;
  color?: string;
  summary?: string;
  summary_source?: string;
}

export interface BookmarkResponse {
  ok: true;
  bookmark: BookmarkItem;
}

export interface HealthServicesResponse {
  ok: boolean;
  up: Record<string, boolean>;
  error?: string;
}

export interface NowResponse {
  ok: boolean;
  items: Array<Record<string, unknown>>;
}

export interface LibraryResponse {
  ok: boolean;
  items: Array<Record<string, unknown>>;
  total: number;
}

export interface ReadingResponse {
  ok: boolean;
  reason?: string;
  authenticated?: boolean;
  [key: string]: unknown;
}

export interface TeamFeedResponse {
  ok: boolean;
  decisions: Array<Record<string, unknown>>;
  current: Record<string, unknown>;
}

export interface SessionsResponse {
  sessions: Array<Record<string, unknown>>;
}

export interface TokenListResponse {
  tokens: Array<Record<string, unknown>>;
}

export interface WhoamiResponse {
  ok: boolean;
  user: string;
}

export interface BindResponse {
  ok: boolean;
  bind: Record<string, VaultStatus | null>;
}

/** 专辑行（`count` 可为 null，和曲目模型不是同一个形状）。 */
export interface MusicAlbum {
  id?: string;
  ref: string;
  count: number | null;
  title: string;
  sub?: string;
  image?: string;
  year?: number | null;
}

/** 艺人行。 */
export interface MusicArtist {
  ref: string;
  title: string;
  sub?: string;
  image?: string;
}

/** 本地 m3u 歌单行。 */
export interface MusicPlaylist {
  name: string;
  path: string;
  count: number;
}

export interface PlayerResolveResponse {
  ok: boolean;
  error?: string;
  tracks: Array<Record<string, unknown>>;
}

export interface PlayerLyricsResponse {
  ok: boolean;
  lines: Array<[number, string]>;
}

export interface PlayerHistoryResponse {
  ok: boolean;
  items: Array<Record<string, unknown>>;
}

export interface PublishTokenListResponse {
  ok: boolean;
  count: number;
  tokens: Array<Record<string, unknown>>;
}

export interface AskResponse {
  ok: boolean;
  reply: string;
  pending?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export interface AgentChatResponse {
  start?: boolean;
  t?: string;
  done?: boolean;
  error?: string;
}

export interface DeckResponse {
  ok: boolean;
  user: User;
  services: ServiceCard[];
  resume: Array<Record<string, unknown>>;
  now: Array<Record<string, unknown>>;
  agents: Array<{ key: string; label: string }>;
  [key: string]: unknown;
}

export interface MeResponse {
  ok: true;
  user: MeUser;
}

export interface NotificationsResponse {
  events: Array<Record<string, unknown>>;
  unread: number;
  watching: boolean;
}

export interface SSOAppsResponse {
  ok: true;
  apps: Array<Record<string, unknown>>;
}

/** 个人书架条目（decisions/0097）。book_id 是 Calibre books.id 的字符串形式。 */
export interface BookshelfItem {
  book_id: string;
  title: string;
  author: string;
  cover_url: string;
  read_then: string;
  read_url: string;
  available: boolean | null;
  added_at: number;
  record: ReadingRecordState | null;
}

export interface ReadingRecordState {
  progress: number;
  note: string;
  created_at: number;
  updated_at: number;
}

export interface BookshelfListResponse {
  ok: true;
  items: BookshelfItem[];
  total: number;
  offset: number;
  limit: number;
  has_more: boolean;
  degraded: boolean;
}

export interface BookshelfAdd {
  book_id: string;
}

export interface ReadingRecordUpsert {
  progress: number;
  note?: string;
}

export interface ReadingRecordItem extends ReadingRecordState {
  book_id: string;
  title: string;
  author: string;
  cover_url: string;
}

export interface ReadingRecordListResponse {
  ok: true;
  items: ReadingRecordItem[];
  total: number;
  offset: number;
  limit: number;
  has_more: boolean;
}
