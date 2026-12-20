-- Shortlist requests from /find (founding beta, Dec 2026).
--
-- Holds personal data: name, WhatsApp number, email. RLS is on with NO
-- policies, so the public (anon) key can't read or write it; only the
-- backend's service role can. Keep it that way.
--
-- Retention: the form promises "up to 6 months" and deletion on request.
-- To honour that, run the delete at the bottom monthly.
--
-- Run ONCE in the Supabase SQL Editor. Idempotent: safe to re-run.

create table if not exists public.shortlist_requests (
    id           bigint generated always as identity primary key,
    created_at   timestamptz not null default now(),
    status       text not null default 'new'
                 check (status in ('new', 'contacted', 'sent', 'paid', 'closed')),
    where_now    text,            -- nairobi | kenya | abroad
    areas        text[] not null default '{}',
    other_area   text,            -- typed area we don't index (searched by hand)
    ref          text,            -- channel from the landing URL (?ref=fb-kilimani)
    via          text,            -- placement tapped (property, segment, header...)
    budget       text,            -- key from find.BUDGETS
    bedrooms     text,            -- any | 1 | 2 | 3 | 4 (= 4+)
    must_haves   text[] not null default '{}',
    move_when    text,
    name         text,
    phone        text not null,
    email        text,
    consent      boolean not null check (consent),
    shown_slugs  text[] not null default '{}',   -- what the results page showed
    notes        text             -- yours: what you sent, what they said
);

-- Added after the first draft; harmless if the column already exists.
alter table public.shortlist_requests add column if not exists other_area text;
alter table public.shortlist_requests add column if not exists ref text;
alter table public.shortlist_requests add column if not exists via text;

alter table public.shortlist_requests enable row level security;
revoke all on public.shortlist_requests from anon, authenticated;
grant select, insert, update, delete on public.shortlist_requests to service_role;
grant usage, select on sequence public.shortlist_requests_id_seq to service_role;

-- Monthly retention clean-up (run by hand):
-- delete from public.shortlist_requests where created_at < now() - interval '6 months';
