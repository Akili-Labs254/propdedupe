-- Per-segment advert counts for the "what it costs" block on segment
-- pages: how many adverts we collected for a suburb (and suburb x beds),
-- how many distinct homes they collapse to, how many are on both portals,
-- and when the newest of them was last checked.
--
-- Run ONCE in the Supabase SQL Editor (takes ~30s). Then, after every
-- rebuild, alongside the vacuums:
--     refresh materialized view suburb_adverts;
--
-- Materialized, not a plain view: the join over ~70k listings takes 6s
-- for one big suburb and 25s for all of them (Dec 2026), far too slow to
-- run per page view. ~1,000 rows once built.
--
-- If it isn't refreshed after a rebuild the numbers are a build out of
-- date, not wrong in kind: it's keyed by suburb, never by property id.
-- The page hides the block if the matview is missing or inconsistent.

drop materialized view if exists suburb_adverts;
create materialized view suburb_adverts as
select
    p.suburb,
    p.category,
    p.bedrooms,
    grouping(p.bedrooms) = 1                                 as is_suburb_total,
    count(*)                                                 as adverts,
    count(distinct p.id)                                     as homes,
    count(distinct p.id) filter (where p.source_count > 1)   as on_both,
    max(l.last_seen)                                         as last_checked
from listings l
join properties p on p.id = l.property_id
where l.status = 'active' and p.status = 'active' and p.suburb is not null
group by grouping sets ((p.suburb, p.category), (p.suburb, p.category, p.bedrooms));

create index if not exists idx_suburb_adverts_lookup
    on suburb_adverts (suburb, category, is_suburb_total, bedrooms);

-- Matviews have no RLS: lock it the same way as everything else.
revoke all on suburb_adverts from anon, authenticated;
grant select on suburb_adverts to service_role;
