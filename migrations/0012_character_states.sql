-- Visible character states (config character_states): what a camera can see change on a character over the story (an injury, dirt, wet or torn
-- clothes, a prop carried, a changed hairstyle), from one scene to another. Mood, knowledge and relationships are not states.
create table if not exists character_states (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  series_id uuid not null references series(id) on delete cascade,
  character_id uuid not null references characters(id) on delete cascade,
  code text not null,
  kind text not null check (kind in ('injury','dirt','wet','damage','prop','hair','other')),
  description text not null,
  affects_face boolean not null default false,
  start_episode int not null,
  start_scene int not null,
  end_episode int,
  end_scene int,
  unique (series_id, character_id, code)
);
create index if not exists character_states_series on character_states (series_id);
