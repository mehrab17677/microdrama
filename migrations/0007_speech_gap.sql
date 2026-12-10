-- Natural speech elements: the silence a writer asks for before a line (none = the ordinary line gap).
alter table dialogue_lines add column if not exists gap text not null default 'none';
alter table dialogue_lines drop constraint if exists dialogue_lines_gap_check;
alter table dialogue_lines add constraint dialogue_lines_gap_check check (gap in ('none','short','medium','long'));
