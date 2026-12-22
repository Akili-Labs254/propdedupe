-- suburb_stats: plain view -> materialized view. Run ONCE in the Supabase
-- SQL Editor (takes a few seconds). Then, after every rebuild, alongside
-- the vacuums (runbook step 5):
--     refresh materialized view suburb_stats;
--
-- Why (22 Dec 2026): as a plain view, every query re-ran the percentile
-- aggregation over all of `properties`, and filters on suburb/category
-- don't push down through GROUPING SETS. One homepage query measured
-- 4.6 s; the homepage ran two, every segment page three. The numbers only
-- change when a rebuild runs, so computing them once per rebuild is
-- exactly right. ~1,000 rows.
--
-- Same definition as price_range_percentiles.sql. Nothing else depends on
-- the view (checked via pg_depend), so dropping it is safe.

drop view if exists suburb_stats;
drop materialized view if exists suburb_stats;
create materialized view suburb_stats as
select
    suburb,
    category,
    bedrooms,
    grouping(bedrooms) = 1              as is_suburb_total,
    count(*)                            as property_count,
    percentile_disc(0.05) within group (order by price)
        filter (where price is not null) as low_price,
    percentile_disc(0.95) within group (order by price)
        filter (where price is not null) as high_price,
    percentile_cont(0.5) within group (order by price)
        filter (where price is not null) as median_price
from properties
where status = 'active' and suburb is not null
group by grouping sets ((suburb, category), (suburb, category, bedrooms));

create index if not exists idx_suburb_stats_lookup
    on suburb_stats (category, is_suburb_total, suburb, bedrooms);

-- Matviews have no RLS: lock it the same way as everything else.
revoke all on suburb_stats from anon, authenticated;
grant select on suburb_stats to service_role;
