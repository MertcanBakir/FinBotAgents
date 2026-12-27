-- Test only. Requires bootstrap_platform and public.instruments in a disposable database.
begin;

-- Not exposed through PostgREST. Only the trusted analysis backend may use it.
create schema analysis_backend;
revoke all on schema analysis_backend from public, anon, authenticated;
do $$ begin
    if not exists (select 1 from pg_roles where rolname = 'lucrari_analysis_backend') then
        create role lucrari_analysis_backend nologin;
    end if;
    if exists (select 1 from pg_roles where rolname = 'lucrari_analysis_backend'
        and (rolcanlogin or rolbypassrls or rolsuper)) then
        raise exception 'analysis_backend_role_has_unsafe_attributes';
    end if;
end $$;
revoke lucrari_analysis_backend from anon, authenticated;
grant lucrari_analysis_backend to postgres;
grant usage on schema analysis_backend to lucrari_analysis_backend;
grant usage on schema public to lucrari_analysis_backend;
grant select on public.instruments to lucrari_analysis_backend;
create policy analysis_backend_read_us_catalog on public.instruments
    for select to lucrari_analysis_backend
    using (market = 'NASDAQ100' and asset_type = 'stock');

create table analysis_backend.connections (
    id uuid primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    provider text not null,
    name text not null default '' constraint analysis_connection_name
        check (length(name)<=80 and name !~ '[[:cntrl:]]'),
    secret_ciphertext text,
    status text not null check (status in ('active', 'revoked')),
    created_at timestamptz not null default clock_timestamp(),
    verified_at timestamptz not null,
    unique (user_id, id),
    check ((status = 'active') = (secret_ciphertext is not null))
);
create index analysis_connections_user on analysis_backend.connections(user_id, created_at desc);

create table analysis_backend.jobs (
    id uuid primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    auth_type text not null default 'api_key' constraint analysis_jobs_auth_type
        check (auth_type in ('api_key','personal_chatgpt')),
    request_key uuid not null,
    request_hash text not null,
    request jsonb not null,
    model_settings jsonb not null,
    status text not null check (status in ('reserved', 'running', 'success', 'partial', 'failed', 'timed_out')),
    stage text not null default 'accepted' check (stage in ('accepted','analysis','persisting','finished')),
    created_at timestamptz not null default clock_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    lease_token uuid,
    lease_until timestamptz not null,
    hard_deadline timestamptz not null,
    report_path text,
    report_sha256 text,
    error_code text,
    unique (user_id, request_key),
    unique (user_id, id),
    check ((status in ('success','partial','failed','timed_out')) = (finished_at is not null)),
    check (status not in ('success','partial') or (report_path is not null and report_sha256 is not null)),
    check (hard_deadline > created_at),
    check (lease_until <= hard_deadline)
);
create index analysis_jobs_reserved_created on analysis_backend.jobs(created_at,id) where status = 'reserved';
create index analysis_jobs_user_created on analysis_backend.jobs(user_id, created_at desc, id desc);
create index analysis_jobs_active on analysis_backend.jobs(lease_until) where status in ('reserved','running');
create unique index analysis_jobs_report_path on analysis_backend.jobs(report_path) where report_path is not null;

create table analysis_backend.memory (
    analysis_id uuid primary key,
    user_id uuid not null,
    ticker text not null,
    analysis_date date not null,
    created_at timestamptz not null,
    decision jsonb not null,
    outcome jsonb,
    resolved_at timestamptz,
    evaluation_token uuid,
    evaluation_until timestamptz,
    next_evaluation_at timestamptz,
    evaluation_attempts integer not null default 0 check (evaluation_attempts >= 0),
    last_evaluation_code text,
    job_id uuid,
    sector text,
    asset_type text,
    analysis_horizon text,
    target_trading_days smallint,
    finbotagents_version text,
    source text,
    status text NOT NULL,
    report_quality text,
    research_rating text,
    reference_price numeric,
    reference_date date,
    currency text,
    benchmark text,
    excluded_reason text,
    evaluation_due_date date,
    evaluation_start_date date,
    evaluation_end_date date,
    evaluation_start_price numeric,
    evaluation_end_price numeric,
    stock_return_pct numeric,
    benchmark_return_pct numeric,
    alpha_pct numeric,
    max_drawdown_pct numeric,
    max_upside_pct numeric,
    period_high numeric,
    period_low numeric,
    directional_result text,
    relative_result text,
    evaluation_summary text,
    check ((outcome is null) = (resolved_at is null)),
    UNIQUE(user_id,analysis_id),
    UNIQUE(job_id),
    FOREIGN KEY(user_id,job_id) REFERENCES analysis_backend.jobs(user_id,id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES auth.users(id) ON DELETE CASCADE,
    CHECK (status IN ('PENDING','EVALUATING','EVALUATED','RETRY','FAILED','EXCLUDED')),
    CHECK (research_rating IS NOT NULL AND research_rating IN ('Buy','Hold','Sell','REVIEW')),
    CHECK (
        source IS NOT NULL AND ((source='mobile' AND job_id IS NOT NULL AND job_id=analysis_id)
        OR (source='cli' AND job_id IS NULL))
        AND finbotagents_version IS NOT NULL AND target_trading_days IS NOT NULL
        AND analysis_horizon IS NOT NULL AND (analysis_horizon,target_trading_days) IN
        (('short_1m',21),('medium_3m',63),('long_12m',252))
        AND (status='EVALUATED')=(resolved_at IS NOT NULL)
    )
);

create index analysis_memory_context on analysis_backend.memory(user_id, ticker, resolved_at desc, analysis_id desc);
create index analysis_memory_due on analysis_backend.memory(next_evaluation_at) where outcome is null;

create table analysis_backend.rate_limits (
    user_id uuid not null references auth.users(id) on delete cascade,
    action text not null,
    window_start timestamptz not null,
    hits integer not null check (hits > 0),
    primary key (user_id, action)
);

alter table analysis_backend.connections enable row level security;
alter table analysis_backend.jobs enable row level security;
alter table analysis_backend.memory enable row level security;
alter table analysis_backend.rate_limits enable row level security;
create policy backend_connections on analysis_backend.connections to lucrari_analysis_backend using (true) with check (true);
create policy backend_jobs on analysis_backend.jobs to lucrari_analysis_backend using (true) with check (true);
create policy backend_memory on analysis_backend.memory to lucrari_analysis_backend using (true) with check (true);
create policy backend_limits on analysis_backend.rate_limits to lucrari_analysis_backend using (true) with check (true);
revoke all on all tables in schema analysis_backend from public, anon, authenticated;
grant select, insert, update, delete on all tables in schema analysis_backend to lucrari_analysis_backend;
alter default privileges in schema analysis_backend revoke all on tables from public, anon, authenticated;
alter default privileges in schema analysis_backend revoke execute on functions from public;

-- Private reports: no client storage policies; backend proxies owned objects.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('analysis-reports', 'analysis-reports', false, 2097152, array['application/json'])
on conflict (id) do nothing;
do $$ begin
    if exists (select 1 from storage.buckets where id = 'analysis-reports' and public) then
        raise exception 'analysis_reports_bucket_must_be_private';
    end if;
end $$;

-- Read metadata only for safe orphan discovery. Delete objects via Storage API,
-- never by deleting storage.objects rows. No grants to any mobile role.
grant usage on schema storage to lucrari_analysis_backend;
grant select on storage.objects to lucrari_analysis_backend;
create policy analysis_backend_report_metadata on storage.objects
    for select to lucrari_analysis_backend using (bucket_id = 'analysis-reports');
create policy analysis_backend_report_metadata_limit on storage.objects as restrictive
    for select to lucrari_analysis_backend using (bucket_id = 'analysis-reports');

create table analysis_backend.provider_model_catalog (
    provider text primary key,
    models jsonb not null,
    refreshed_at timestamptz not null default clock_timestamp(),
    check (jsonb_typeof(models) = 'array')
);

alter table analysis_backend.provider_model_catalog enable row level security;
create policy backend_provider_model_catalog
    on analysis_backend.provider_model_catalog
    to lucrari_analysis_backend
    using (true)
    with check (true);

revoke all on analysis_backend.provider_model_catalog from public, anon, authenticated;
grant select, insert, update, delete
    on analysis_backend.provider_model_catalog
    to lucrari_analysis_backend;

CREATE TABLE analysis_backend.job_model_bindings (
    user_id uuid NOT NULL,
    job_id uuid NOT NULL,
    tier text NOT NULL CHECK (tier IN ('quick','deep')),
    connection_id uuid NOT NULL,
    PRIMARY KEY(job_id,tier),
    FOREIGN KEY(user_id,job_id) REFERENCES analysis_backend.jobs(user_id,id) ON DELETE CASCADE,
    FOREIGN KEY(user_id,connection_id) REFERENCES analysis_backend.connections(user_id,id) DEFERRABLE INITIALLY DEFERRED
);
ALTER TABLE analysis_backend.job_model_bindings ENABLE ROW LEVEL SECURITY;
CREATE POLICY backend_job_model_bindings ON analysis_backend.job_model_bindings
    TO lucrari_analysis_backend USING (true) WITH CHECK (true);
REVOKE ALL ON analysis_backend.job_model_bindings FROM PUBLIC,anon,authenticated;
GRANT SELECT,INSERT,UPDATE,DELETE ON analysis_backend.job_model_bindings TO lucrari_analysis_backend;
CREATE FUNCTION analysis_backend.check_job_bindings() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target uuid; j analysis_backend.jobs; n integer;
BEGIN
    IF TG_TABLE_NAME='jobs' THEN
        target:=CASE WHEN TG_OP='DELETE' THEN OLD.id ELSE NEW.id END;
    ELSE
        target:=CASE WHEN TG_OP='DELETE' THEN OLD.job_id ELSE NEW.job_id END;
    END IF;
    SELECT * INTO j FROM analysis_backend.jobs WHERE id=target;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT count(*) INTO n FROM analysis_backend.job_model_bindings WHERE job_id=target;
    IF jsonb_typeof(j.model_settings->'quick') IS DISTINCT FROM 'object'
       OR jsonb_typeof(j.model_settings->'deep') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'invalid_model_snapshot' USING ERRCODE='23514';
    END IF;
    IF j.auth_type='personal_chatgpt' THEN
        IF n<>0 OR (j.model_settings->'quick'->>'provider') IS DISTINCT FROM 'chatgpt'
                OR (j.model_settings->'deep'->>'provider') IS DISTINCT FROM 'chatgpt' THEN
            RAISE EXCEPTION 'invalid_personal_bindings' USING ERRCODE='23514';
        END IF;
    ELSIF n<>2 OR EXISTS (
        SELECT 1 FROM analysis_backend.job_model_bindings b
        JOIN analysis_backend.connections c ON (c.user_id,c.id)=(b.user_id,b.connection_id)
        WHERE b.job_id=target AND (c.provider='chatgpt'
            OR c.provider IS DISTINCT FROM j.model_settings->b.tier->>'provider'
            OR jsonb_typeof(j.model_settings->b.tier->'model') IS DISTINCT FROM 'string')
    ) THEN
        RAISE EXCEPTION 'invalid_api_bindings' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION analysis_backend.check_job_bindings() FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION analysis_backend.check_job_bindings() TO lucrari_analysis_backend;
CREATE CONSTRAINT TRIGGER check_analysis_job_bindings AFTER INSERT OR UPDATE ON analysis_backend.jobs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION analysis_backend.check_job_bindings();
CREATE CONSTRAINT TRIGGER check_analysis_binding_rows AFTER INSERT OR UPDATE OR DELETE ON analysis_backend.job_model_bindings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION analysis_backend.check_job_bindings();
CREATE FUNCTION analysis_backend.immutable_connection_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id,NEW.user_id,NEW.provider) IS DISTINCT FROM (OLD.id,OLD.user_id,OLD.provider) THEN
        RAISE EXCEPTION 'connection_identity_is_immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION analysis_backend.immutable_connection_identity() FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION analysis_backend.immutable_connection_identity() TO lucrari_analysis_backend;
CREATE TRIGGER connection_identity_guard BEFORE UPDATE ON analysis_backend.connections
    FOR EACH ROW EXECUTE FUNCTION analysis_backend.immutable_connection_identity();
CREATE FUNCTION analysis_backend.immutable_job_configuration() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id,NEW.user_id,NEW.request_key,NEW.request_hash,NEW.request,NEW.model_settings,NEW.auth_type)
       IS DISTINCT FROM (OLD.id,OLD.user_id,OLD.request_key,OLD.request_hash,OLD.request,OLD.model_settings,OLD.auth_type) THEN
        RAISE EXCEPTION 'job_configuration_is_immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION analysis_backend.immutable_job_configuration() FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION analysis_backend.immutable_job_configuration() TO lucrari_analysis_backend;
CREATE TRIGGER job_configuration_guard BEFORE UPDATE ON analysis_backend.jobs
    FOR EACH ROW EXECUTE FUNCTION analysis_backend.immutable_job_configuration();
CREATE FUNCTION analysis_backend.immutable_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' OR EXISTS (SELECT 1 FROM analysis_backend.jobs WHERE id=OLD.job_id) THEN
        RAISE EXCEPTION 'job_binding_is_immutable' USING ERRCODE='23514';
    END IF;
    RETURN OLD;
END $$;
REVOKE ALL ON FUNCTION analysis_backend.immutable_binding() FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION analysis_backend.immutable_binding() TO lucrari_analysis_backend;
CREATE TRIGGER binding_update_guard BEFORE UPDATE OR DELETE ON analysis_backend.job_model_bindings
    FOR EACH ROW EXECUTE FUNCTION analysis_backend.immutable_binding();

CREATE INDEX memory_lookup ON analysis_backend.memory(user_id,ticker,analysis_horizon,resolved_at DESC)
    WHERE status='EVALUATED';
CREATE INDEX memory_sector ON analysis_backend.memory(user_id,sector,analysis_horizon,resolved_at DESC)
    WHERE status='EVALUATED';
CREATE INDEX memory_by_date ON analysis_backend.memory(user_id,analysis_date DESC);
CREATE INDEX memory_due_status ON analysis_backend.memory(status,next_evaluation_at)
    WHERE status IN ('PENDING','RETRY');

CREATE TABLE analysis_backend.trader_evaluations (
    analysis_id uuid PRIMARY KEY, user_id uuid NOT NULL,
    action text NOT NULL, execution_status text NOT NULL, price_status text NOT NULL,
    reference_price numeric, reference_date date, entry_price numeric, stop_loss numeric,
    trigger_price numeric, trigger_rule text, trigger_condition text, sell_intent text,
    entry_source text, stop_source text, timing_reasoning text, created_at timestamptz NOT NULL,
    trigger_result text, triggered_at date, days_to_trigger smallint, entry_reached boolean,
    simulated_entry_price numeric, simulated_entry_date date, stop_hit boolean, stop_hit_date date,
    simulated_exit_price numeric, simulated_exit_date date, exit_reason text,
    simulated_return_pct numeric, max_favorable_excursion_pct numeric, max_adverse_excursion_pct numeric,
    evaluation_result text, evaluation_summary text, evaluated_at timestamptz,
    FOREIGN KEY(user_id,analysis_id) REFERENCES analysis_backend.memory(user_id,analysis_id) ON DELETE CASCADE
);
CREATE INDEX trader_results ON analysis_backend.trader_evaluations(user_id,action,evaluation_result);
CREATE TABLE analysis_backend.analysis_stats (
    analysis_id uuid PRIMARY KEY, user_id uuid NOT NULL, created_at timestamptz NOT NULL,
    quick_provider text, quick_model text, deep_provider text, deep_model text,
    research_depth smallint, selected_analysts text[], language text,
    duration_seconds double precision, pre_analysis_seconds double precision, graph_seconds double precision,
    llm_calls integer NOT NULL, input_tokens bigint NOT NULL, output_tokens bigint NOT NULL,
    total_tokens bigint GENERATED ALWAYS AS (input_tokens+output_tokens) STORED,
    usage_missing integer NOT NULL, usage_complete boolean NOT NULL CHECK (NOT usage_complete OR (usage_missing=0 AND llm_calls>0)),
    data_access_count integer, error_count integer, memory_records_used integer, memory_context_chars integer,
    agent_stats jsonb, provider_stats jsonb,
    FOREIGN KEY(user_id,analysis_id) REFERENCES analysis_backend.memory(user_id,analysis_id) ON DELETE CASCADE
);
CREATE INDEX stats_by_date ON analysis_backend.analysis_stats(user_id,created_at DESC);
ALTER TABLE analysis_backend.trader_evaluations ENABLE ROW LEVEL SECURITY;
ALTER TABLE analysis_backend.analysis_stats ENABLE ROW LEVEL SECURITY;
CREATE POLICY backend_trader ON analysis_backend.trader_evaluations TO lucrari_analysis_backend USING (true) WITH CHECK (true);
CREATE POLICY backend_stats ON analysis_backend.analysis_stats TO lucrari_analysis_backend USING (true) WITH CHECK (true);
REVOKE ALL ON analysis_backend.trader_evaluations,analysis_backend.analysis_stats FROM PUBLIC,anon,authenticated;
GRANT SELECT,INSERT,UPDATE ON analysis_backend.trader_evaluations,analysis_backend.analysis_stats TO lucrari_analysis_backend;
COMMIT;
