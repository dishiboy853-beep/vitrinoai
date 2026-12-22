-- VITRINO AI STUDIO: asosiy sxema. ID lar tasodifiy (uuid hex) — taxmin qilib bo'lmaydi.

CREATE TABLE users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','moderator','admin')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','blocked')),
  email_verified INTEGER NOT NULL DEFAULT 0,
  avatar_path TEXT,
  failed_logins INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  storage_quota_mb INTEGER,
  created_at TEXT NOT NULL,
  last_login_at TEXT,
  last_active_at TEXT
);
CREATE INDEX idx_users_role ON users(role);
CREATE INDEX idx_users_status ON users(status);

CREATE TABLE sessions (
  id TEXT PRIMARY KEY,                -- token SHA-256 (token o'zi saqlanmaydi)
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf_token TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  ip TEXT,
  user_agent TEXT
);
CREATE INDEX idx_sessions_user ON sessions(user_id);
CREATE INDEX idx_sessions_expires ON sessions(expires_at);

CREATE TABLE email_tokens (
  id TEXT PRIMARY KEY,                -- token SHA-256
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  purpose TEXT NOT NULL CHECK (purpose IN ('verify','reset')),
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT
);
CREATE INDEX idx_email_tokens_user ON email_tokens(user_id);

CREATE TABLE projects (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft',
  style_id TEXT,
  settings TEXT NOT NULL DEFAULT '{}',
  timeline_rev INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_projects_user ON projects(user_id, updated_at DESC);

-- Foydalanuvchi media kutubxonasi
CREATE TABLE media_assets (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('video','image','audio')),
  orig_name TEXT NOT NULL,
  ext TEXT NOT NULL,
  size_bytes INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT,
  status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('ready','error')),
  error TEXT,
  duration REAL,
  width INTEGER,
  height INTEGER,
  fps REAL,
  has_audio INTEGER NOT NULL DEFAULT 0,
  video_codec TEXT,
  audio_codec TEXT,
  bit_rate INTEGER,
  container TEXT,
  has_thumb INTEGER NOT NULL DEFAULT 0,
  has_proxy INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_assets_user ON media_assets(user_id, created_at DESC);

-- Asset ni loyihaga biriktirish
CREATE TABLE project_assets (
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
  added_at TEXT NOT NULL,
  PRIMARY KEY (project_id, asset_id)
);
CREATE INDEX idx_project_assets_asset ON project_assets(asset_id);

CREATE TABLE analysis_results (
  id TEXT PRIMARY KEY,
  asset_id TEXT NOT NULL REFERENCES media_assets(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                 -- scenes, silence, black, motion, beats, peaks, sync, transcript, duplicates
  engine TEXT NOT NULL,               -- qaysi vosita bajargani (ffmpeg, numpy, faster-whisper ...)
  data TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (asset_id, kind)
);

CREATE TABLE analysis_jobs (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
  asset_id TEXT REFERENCES media_assets(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                 -- analyze, proxy, transcribe, model_download
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','error','canceled')),
  progress REAL NOT NULL DEFAULT 0,
  stage TEXT,
  params TEXT NOT NULL DEFAULT '{}',
  result TEXT,
  error TEXT,
  log TEXT NOT NULL DEFAULT '',
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  heartbeat_at TEXT
);
CREATE INDEX idx_analysis_jobs_status ON analysis_jobs(status, created_at);
CREATE INDEX idx_analysis_jobs_asset ON analysis_jobs(asset_id);
CREATE INDEX idx_analysis_jobs_project ON analysis_jobs(project_id);

CREATE TABLE timeline_clips (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  track TEXT NOT NULL,                -- V1,V2,I1,T1,S1,A1,A2
  kind TEXT NOT NULL CHECK (kind IN ('video','image','audio','text','subtitle')),
  asset_id TEXT REFERENCES media_assets(id) ON DELETE RESTRICT,
  src_in REAL NOT NULL DEFAULT 0,
  src_out REAL NOT NULL DEFAULT 0,
  tl_start REAL NOT NULL DEFAULT 0,
  tl_duration REAL NOT NULL DEFAULT 0,
  speed REAL NOT NULL DEFAULT 1,
  volume REAL NOT NULL DEFAULT 1,
  fade_in REAL NOT NULL DEFAULT 0,
  fade_out REAL NOT NULL DEFAULT 0,
  transition TEXT NOT NULL DEFAULT '{}',
  effects TEXT NOT NULL DEFAULT '{}',
  content TEXT NOT NULL DEFAULT '{}', -- text/subtitle: {text, style}
  label TEXT,
  sort_idx INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_clips_project ON timeline_clips(project_id, track, tl_start);
CREATE INDEX idx_clips_asset ON timeline_clips(asset_id);

CREATE TABLE edit_plans (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  group_id TEXT NOT NULL,             -- bir so'rovdan chiqqan variantlar guruhi
  variant TEXT NOT NULL,
  style_id TEXT NOT NULL,
  prompt TEXT NOT NULL DEFAULT '',
  engine TEXT NOT NULL,
  plan TEXT NOT NULL,                 -- timeline JSON + izohlar
  created_at TEXT NOT NULL,
  applied_at TEXT
);
CREATE INDEX idx_plans_project ON edit_plans(project_id, created_at DESC);

CREATE TABLE render_jobs (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','error','canceled')),
  progress REAL NOT NULL DEFAULT 0,
  stage TEXT,
  settings TEXT NOT NULL DEFAULT '{}',
  snapshot TEXT NOT NULL,             -- render boshlangan paytdagi timeline (o'zgarmas nusxa)
  error TEXT,
  log TEXT NOT NULL DEFAULT '',
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  heartbeat_at TEXT
);
CREATE INDEX idx_render_jobs_status ON render_jobs(status, created_at);
CREATE INDEX idx_render_jobs_project ON render_jobs(project_id, created_at DESC);
CREATE INDEX idx_render_jobs_user ON render_jobs(user_id);

CREATE TABLE render_outputs (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL UNIQUE REFERENCES render_jobs(id) ON DELETE CASCADE,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rel_path TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  duration REAL NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  fps REAL,
  video_codec TEXT,
  has_audio INTEGER NOT NULL DEFAULT 0,
  verified INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_render_outputs_project ON render_outputs(project_id);

CREATE TABLE ai_models (
  id TEXT PRIMARY KEY,                -- masalan: algorithmic-core, whisper, ollama-llm
  name TEXT NOT NULL,
  kind TEXT NOT NULL,                 -- algorithm | stt | llm | vlm
  description TEXT NOT NULL DEFAULT '',
  license TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 0,
  min_ram_gb REAL NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);

CREATE TABLE ai_model_settings (
  model_id TEXT NOT NULL REFERENCES ai_models(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  PRIMARY KEY (model_id, key)
);

CREATE TABLE templates (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  style_id TEXT NOT NULL,
  settings TEXT NOT NULL DEFAULT '{}',
  enabled INTEGER NOT NULL DEFAULT 1,
  builtin INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE trends (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  how_it_works TEXT NOT NULL DEFAULT '',
  engine_support TEXT NOT NULL DEFAULT 'no' CHECK (engine_support IN ('yes','partial','no')),
  source TEXT NOT NULL DEFAULT 'manual',   -- seed | manual
  source_url TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  updated_by TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE notifications (
  id TEXT PRIMARY KEY,
  user_id TEXT REFERENCES users(id) ON DELETE CASCADE,  -- NULL = barcha foydalanuvchilarga e'lon
  kind TEXT NOT NULL DEFAULT 'announcement',            -- announcement | news | system
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  created_by TEXT,
  created_at TEXT NOT NULL,
  expires_at TEXT
);
CREATE INDEX idx_notifications_user ON notifications(user_id, created_at DESC);

CREATE TABLE notification_reads (
  notification_id TEXT NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  read_at TEXT NOT NULL,
  PRIMARY KEY (notification_id, user_id)
);

CREATE TABLE admin_audit_logs (
  id TEXT PRIMARY KEY,
  admin_id TEXT,
  admin_email TEXT,
  action TEXT NOT NULL,
  target_type TEXT,
  target_id TEXT,
  details TEXT NOT NULL DEFAULT '{}',
  ip TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_audit_created ON admin_audit_logs(created_at DESC);

CREATE TABLE security_events (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,                 -- login_failed, account_locked, forbidden, csrf_failed, rate_limited ...
  user_id TEXT,
  email TEXT,
  ip TEXT,
  details TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_security_created ON security_events(created_at DESC);

CREATE TABLE error_logs (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,               -- api | worker | render | analysis
  message TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '',
  user_id TEXT,
  path TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_error_logs_created ON error_logs(created_at DESC);

CREATE TABLE platform_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by TEXT
);
