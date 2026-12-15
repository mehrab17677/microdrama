-- New references instead of re-rolls (config repair_refs): a shot that fails the same way twice gets a new keyframe drawn from its failed frame and the
-- guidance of the check, and a new still that leads to a pass joins a per-character reference bank that later shots use.
alter table character_assets drop constraint if exists character_assets_kind_check;
alter table character_assets add constraint character_assets_kind_check check (kind in ('master','turnaround','expression','wardrobe','pose','lineup','voice_sample','repair_ref'));
alter table character_assets add column if not exists uses int not null default 0;
alter table character_assets add column if not exists passes int not null default 0;
create table if not exists repair_log (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  series_id uuid not null references series(id) on delete cascade,
  shot_id uuid not null references shots(id) on delete cascade,
  attempt int not null,
  category text,
  guidance jsonb not null default '{}',
  prev_frame_key text,
  ref_asset_id uuid references character_assets(id) on delete set null,
  bank_ids uuid[] not null default '{}',
  outcome text not null default 'pending' check (outcome in ('pending','passed','failed'))
);
create index if not exists repair_log_shot on repair_log (shot_id);
