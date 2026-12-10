-- Gate 2 (story review) becomes three sections: summary, cast (characters, sets, wardrobe), script (beat sheet and scripts).
-- Gates 3, 4 and 5 keep their numbers.

-- a series paused at the old single gate 2 is moved to the last section (its graph checkpoint cannot resume, finish or discard it before upgrading)
alter table series drop constraint if exists series_current_stage_check;
update series set current_stage = 'gate2_script' where current_stage = 'gate2';
alter table series add constraint series_current_stage_check check (current_stage in
  ('gate0','gate1','story','gate2_summary','gate2_cast','gate2_script','visual','gate3','build','qa','gate4','gate5','delivery','done'));

alter table gate_decisions add column if not exists section text;
alter table gate_decisions drop constraint if exists gate_decisions_section_check;
alter table gate_decisions add constraint gate_decisions_section_check check (section is null or section in ('summary','cast','script'));
update gate_decisions set section = 'script' where gate = 2 and section is null;

-- one decision per (series, gate, section, round)
do $$
declare c text;
begin
  select conname into c from pg_constraint
   where conrelid = 'gate_decisions'::regclass and contype = 'u' and pg_get_constraintdef(oid) like '%series_id, gate, round%';
  if c is not null then execute format('alter table gate_decisions drop constraint %I', c); end if;
end $$;
create unique index if not exists gate_decisions_series_gate_section_round on gate_decisions (series_id, gate, coalesce(section, ''), round);
