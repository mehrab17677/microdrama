-- Chained shots (config last_frame_handoff): the real last frame of a finished shot becomes the start frame of the next shot in a continuous run.
-- A successor waits in 'chain_wait' (no keyframe of its own) until its predecessor's final clip exists. jobs.priority orders claims so the longest
-- remaining chain goes first when a vendor's concurrency is the bottleneck.
alter table shots add column if not exists last_frame_r2_key text;
alter table shots drop constraint if exists shots_status_check;
alter table shots add constraint shots_status_check check (status in ('planned','chain_wait','keyframe_ready','rendering','rendered','syncing','ready','qa_passed','qa_failed','needs_human'));
alter table jobs add column if not exists priority smallint not null default 0;
