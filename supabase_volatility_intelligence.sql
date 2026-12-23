-- VIE dedicated storage. Review and apply manually before using --storage supabase.
-- No permissions are granted to anon/authenticated; server-side service role is required.

create table if not exists public.vie_snapshots (
  snapshot_id uuid primary key,
  provider text not null,
  asset text not null,
  received_at timestamptz not null,
  source_timestamp timestamptz,
  status text not null check (status in ('LIVE', 'DELAYED', 'STALE', 'OFFLINE', 'INSUFFICIENT DATA')),
  instrument_count integer not null,
  quote_count integer not null,
  raw_payload jsonb not null,
  quality jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists public.vie_option_quotes (
  provider text not null,
  snapshot_id uuid not null references public.vie_snapshots(snapshot_id),
  instrument_id text not null,
  instrument_name text not null,
  symbol text not null,
  option_type text,
  strike double precision,
  expiration timestamptz,
  time_to_expiration_seconds double precision,
  days_to_expiration double precision,
  underlying_price double precision,
  forward_price double precision,
  bid_price double precision,
  ask_price double precision,
  mid_price double precision,
  mark_price double precision,
  bid_iv double precision,
  ask_iv double precision,
  mid_iv double precision,
  mark_iv double precision,
  provider_mark_iv_raw double precision,
  provider_mark_iv_unit text,
  delta double precision,
  volume double precision,
  open_interest double precision,
  contract_multiplier double precision,
  quote_currency text,
  settlement_currency text,
  exercise_style text,
  settlement_type text,
  risk_free_rate double precision,
  dividend_yield double precision,
  source_timestamp timestamptz,
  received_at timestamptz not null,
  processed_at timestamptz not null,
  data_age_seconds double precision,
  quality_score smallint,
  quality_flags jsonb not null default '[]'::jsonb,
  iv_source text,
  primary key (provider, instrument_id)
);
create index if not exists idx_vie_option_quotes_symbol_expiry
  on public.vie_option_quotes(symbol, expiration);
create index if not exists idx_vie_snapshots_asset_received
  on public.vie_snapshots(asset, received_at desc);

create table if not exists public.vie_latest (
  asset text not null,
  provider text not null,
  snapshot_id uuid not null references public.vie_snapshots(snapshot_id),
  published_at timestamptz not null,
  primary key (asset, provider)
);
create table if not exists public.vie_raw_latest (
  asset text primary key,
  provider text not null,
  received_at timestamptz not null,
  payload jsonb not null
);
create table if not exists public.vie_worker_lease (
  name text primary key,
  worker_id text not null,
  lease_until timestamptz not null
);

alter table public.vie_snapshots enable row level security;
alter table public.vie_option_quotes enable row level security;
alter table public.vie_latest enable row level security;
alter table public.vie_raw_latest enable row level security;
alter table public.vie_worker_lease enable row level security;
revoke all on public.vie_snapshots, public.vie_option_quotes, public.vie_latest, public.vie_raw_latest, public.vie_worker_lease from anon, authenticated;
grant all on public.vie_snapshots, public.vie_option_quotes, public.vie_latest, public.vie_raw_latest, public.vie_worker_lease to service_role;

create or replace function public.claim_vie_worker(p_worker_id text, p_lease_seconds integer default 45)
returns boolean language plpgsql security invoker set search_path = public as $$
declare claimed_id text;
begin
  insert into public.vie_worker_lease(name, worker_id, lease_until)
  values ('collector', p_worker_id, now() + make_interval(secs => greatest(10, p_lease_seconds)))
  on conflict (name) do update
    set worker_id = excluded.worker_id, lease_until = excluded.lease_until
    where vie_worker_lease.lease_until < now() or vie_worker_lease.worker_id = excluded.worker_id
  returning worker_id into claimed_id;
  return claimed_id = p_worker_id;
end;
$$;

create or replace function public.heartbeat_vie_worker(p_worker_id text, p_lease_seconds integer default 45)
returns boolean language plpgsql security invoker set search_path = public as $$
begin
  update public.vie_worker_lease
     set lease_until = now() + make_interval(secs => greatest(10, p_lease_seconds))
   where name = 'collector' and worker_id = p_worker_id;
  return found;
end;
$$;

create or replace function public.release_vie_worker(p_worker_id text)
returns boolean language plpgsql security invoker set search_path = public as $$
begin
  delete from public.vie_worker_lease where name = 'collector' and worker_id = p_worker_id;
  return found;
end;
$$;

create or replace function public.publish_vie_snapshot(p_snapshot jsonb)
returns uuid language plpgsql security invoker set search_path = public as $$
declare sid uuid := (p_snapshot->>'snapshot_id')::uuid;
begin
  insert into public.vie_snapshots(
    snapshot_id, provider, asset, received_at, source_timestamp, status,
    instrument_count, quote_count, raw_payload, quality
  ) values (
    sid, p_snapshot->>'provider', p_snapshot->>'asset', (p_snapshot->>'received_at')::timestamptz,
    nullif(p_snapshot->>'source_timestamp', '')::timestamptz, p_snapshot->>'status',
    (p_snapshot->>'instrument_count')::integer, (p_snapshot->>'quote_count')::integer,
    p_snapshot->'raw_payload', p_snapshot->'quality'
  );

  insert into public.vie_raw_latest(asset, provider, received_at, payload)
  values (p_snapshot->>'asset', p_snapshot->>'provider', (p_snapshot->>'received_at')::timestamptz, p_snapshot->'raw_latest')
  on conflict (asset) do update set provider = excluded.provider, received_at = excluded.received_at, payload = excluded.payload;

  delete from public.vie_option_quotes where provider = p_snapshot->>'provider' and symbol = p_snapshot->>'asset';

  insert into public.vie_option_quotes(
    provider, snapshot_id, instrument_id, instrument_name, symbol, option_type, strike, expiration,
    time_to_expiration_seconds, days_to_expiration, underlying_price, forward_price,
    bid_price, ask_price, mid_price, mark_price, bid_iv, ask_iv, mid_iv, mark_iv, provider_mark_iv_raw, provider_mark_iv_unit, delta,
    volume, open_interest, contract_multiplier, quote_currency, settlement_currency,
    exercise_style, settlement_type, risk_free_rate, dividend_yield, source_timestamp,
    received_at, processed_at, data_age_seconds, quality_score, quality_flags, iv_source
  )
  select p_snapshot->>'provider', sid, q.instrument_id, q.instrument_name, q.symbol, q.option_type, q.strike,
    nullif(q.expiration, '')::timestamptz, q.time_to_expiration_seconds, q.days_to_expiration,
    q.underlying_price, q.forward_price, q.bid_price, q.ask_price, q.mid_price, q.mark_price,
    q.bid_iv, q.ask_iv, q.mid_iv, q.mark_iv, q.provider_mark_iv_raw, q.provider_mark_iv_unit, q.delta, q.volume, q.open_interest,
    q.contract_multiplier, q.quote_currency, q.settlement_currency, q.exercise_style,
    q.settlement_type, q.risk_free_rate, q.dividend_yield,
    nullif(q.source_timestamp, '')::timestamptz, q.received_at::timestamptz,
    q.processed_at::timestamptz, q.data_age_seconds, q.quality_score, q.quality_flags, q.iv_source
  from jsonb_to_recordset(p_snapshot->'quotes') as q(
    instrument_id text, instrument_name text, symbol text, option_type text, strike double precision,
    expiration text, time_to_expiration_seconds double precision, days_to_expiration double precision,
    underlying_price double precision, forward_price double precision, bid_price double precision,
    ask_price double precision, mid_price double precision, mark_price double precision,
    bid_iv double precision, ask_iv double precision, mid_iv double precision, mark_iv double precision,
    provider_mark_iv_raw double precision, provider_mark_iv_unit text,
    delta double precision, volume double precision, open_interest double precision,
    contract_multiplier double precision, quote_currency text, settlement_currency text,
    exercise_style text, settlement_type text, risk_free_rate double precision, dividend_yield double precision,
    source_timestamp text, received_at text, processed_at text, data_age_seconds double precision,
    quality_score smallint, quality_flags jsonb, iv_source text
  );

  insert into public.vie_latest(asset, provider, snapshot_id, published_at)
  values (p_snapshot->>'asset', p_snapshot->>'provider', sid, (p_snapshot->>'received_at')::timestamptz)
  on conflict (asset, provider) do update
     set snapshot_id = excluded.snapshot_id, published_at = excluded.published_at;
  return sid;
end;
$$;

revoke all on function public.claim_vie_worker(text, integer) from public, anon, authenticated;
revoke all on function public.heartbeat_vie_worker(text, integer) from public, anon, authenticated;
revoke all on function public.release_vie_worker(text) from public, anon, authenticated;
revoke all on function public.publish_vie_snapshot(jsonb) from public, anon, authenticated;
grant execute on function public.claim_vie_worker(text, integer) to service_role;
grant execute on function public.heartbeat_vie_worker(text, integer) to service_role;
grant execute on function public.release_vie_worker(text) to service_role;
grant execute on function public.publish_vie_snapshot(jsonb) to service_role;
