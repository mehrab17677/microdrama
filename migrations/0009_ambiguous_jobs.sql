-- A paid submission whose outcome is unknown (the worker died after sending it, or the answer was lost) is parked as 'ambiguous' instead of
-- being sent again: the vendor may already be generating, and charging for, the first request. A person resolves it.
alter table jobs add column if not exists submit_started_at timestamptz;
alter table jobs drop constraint if exists jobs_status_check;
alter table jobs add constraint jobs_status_check check (status in ('queued','running','submitted','succeeded','failed','cancelled','ambiguous'));
