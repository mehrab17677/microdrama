-- OAuth credentials for vendors that have no API key (VOSU signs in through OAuth). One row per vendor.
-- The token set is encrypted with a key held only in an environment variable (VOSU_TOKEN_KEY); the client id of a public OAuth client is not a secret.
create table if not exists vendor_tokens (
  vendor text primary key,
  client_id text not null,
  ciphertext bytea not null,
  updated_at timestamptz not null default now()
);
