-- Story review in three sections (Gate 2a summary, 2b cast, 2c beats and scripts).
-- Characters, sets, wardrobe, beats and scripts become editable rows (the tables are the source of truth);
-- the per-series runtime range replaces the fixed 75 to 90 s window; dialogue lines get the performed text.

alter table characters
  add column if not exists age int,
  add column if not exists personality text not null default '',
  add column if not exists speaks boolean not null default true,
  add column if not exists slot_role text,
  add column if not exists speech_style text not null default '',
  add column if not exists human_edited boolean not null default false,
  add column if not exists edited_at timestamptz;

-- carry the fields that lived only in the bible JSON over to the rows (latest bible of each series)
update characters c
   set age = nullif(j.value->>'age', '')::int,
       personality = coalesce(j.value->>'personality', ''),
       speaks = coalesce((j.value->>'speaks')::boolean, true),
       slot_role = nullif(j.value->>'slot_role', '')
  from (select distinct on (series_id) series_id, content from story_bibles order by series_id, version desc) b,
       jsonb_array_elements(b.content->'characters') j
 where c.series_id = b.series_id and c.code = j.value->>'code';

alter table sets add column if not exists human_edited boolean not null default false;
alter table wardrobe_items add column if not exists human_edited boolean not null default false;
alter table episodes
  add column if not exists beat_edited boolean not null default false,
  add column if not exists script_edited boolean not null default false;

alter table series
  add column if not exists runtime_min_seconds int not null default 75,
  add column if not exists runtime_max_seconds int not null default 90;
alter table series drop constraint if exists series_runtime_range_check;
alter table series add constraint series_runtime_range_check check (runtime_min_seconds < runtime_max_seconds);

-- the line as it should be performed (inline delivery tags); `text` stays the clean spoken words
alter table dialogue_lines add column if not exists tts_text text;

alter table story_bibles
  add column if not exists source text not null default 'generated',
  add column if not exists edited_by uuid references users(id) on delete set null;
alter table story_bibles drop constraint if exists story_bibles_source_check;
alter table story_bibles add constraint story_bibles_source_check check (source in ('generated','edited'));
