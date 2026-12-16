--------------------------------------------------------------------------------
-- WARNING: This file is written by the build process, any manual edits will be lost!
--------------------------------------------------------------------------------

-- binary_sensor__safety [Home Assistant binary_sensor__safety] every <on-change>, bucketed [1 day] across the newest two buckets
-- part 1 of 4:
SELECT
    date_bin(INTERVAL '1 day', time + INTERVAL '480 minute') AS "Bucket",
    entity_id                                                AS "Entity Id",
    count(*)                                                 AS "Rows",
    min(time) + INTERVAL '480 minute'                        AS "Oldest",
    max(time) + INTERVAL '480 minute'                        AS "Newest",
    round(avg("ID"), 1)                                      AS "Id Avg",
    round(min("ID"), 1)                                      AS "Id Min",
    round(max("ID"), 1)                                      AS "Id Max",
    count("ID")                                              AS "Id Count",
    count(DISTINCT "ID")                                     AS "Id Distinct",
    last_value("ID_str" ORDER BY time)                       AS "Id Str",
    count("ID_str")                                          AS "Id Str Count",
    count(DISTINCT "ID_str")                                 AS "Id Str Distinct"
FROM binary_sensor__safety
WHERE
    module = 'homeassistant'
    AND time >= now() - INTERVAL '100 day'
    AND time >= (SELECT max(time) FROM binary_sensor__safety) - INTERVAL '1 day'
GROUP BY "Bucket", entity_id
ORDER BY "Bucket", entity_id;

-- binary_sensor__safety [Home Assistant binary_sensor__safety] every <on-change>, bucketed [1 day] across the newest two buckets
-- part 2 of 4:
SELECT
    date_bin(INTERVAL '1 day', time + INTERVAL '480 minute') AS "Bucket",
    entity_id                                                AS "Entity Id",
    count(*)                                                 AS "Rows",
    min(time) + INTERVAL '480 minute'                        AS "Oldest",
    max(time) + INTERVAL '480 minute'                        AS "Newest",
    round(avg(expiry_time), 1)                               AS "Expiry Time Avg",
    round(min(expiry_time), 1)                               AS "Expiry Time Min",
    round(max(expiry_time), 1)                               AS "Expiry Time Max",
    count(expiry_time)                                       AS "Expiry Time Count",
    count(DISTINCT expiry_time)                              AS "Expiry Time Distinct",
    last_value(expiry_time_str ORDER BY time)                AS "Expiry Time Str",
    count(expiry_time_str)                                   AS "Expiry Time Str Count",
    count(DISTINCT expiry_time_str)                          AS "Expiry Time Str Distinct"
FROM binary_sensor__safety
WHERE
    module = 'homeassistant'
    AND time >= now() - INTERVAL '100 day'
    AND time >= (SELECT max(time) FROM binary_sensor__safety) - INTERVAL '1 day'
GROUP BY "Bucket", entity_id
ORDER BY "Bucket", entity_id;

-- binary_sensor__safety [Home Assistant binary_sensor__safety] every <on-change>, bucketed [1 day] across the newest two buckets
-- part 3 of 4:
SELECT
    date_bin(INTERVAL '1 day', time + INTERVAL '480 minute') AS "Bucket",
    entity_id                                                AS "Entity Id",
    count(*)                                                 AS "Rows",
    min(time) + INTERVAL '480 minute'                        AS "Oldest",
    max(time) + INTERVAL '480 minute'                        AS "Newest",
    last_value(phase_str ORDER BY time)                      AS "Phase Str",
    count(phase_str)                                         AS "Phase Str Count",
    count(DISTINCT phase_str)                                AS "Phase Str Distinct",
    last_value(state ORDER BY time)                          AS "State",
    count(state)                                             AS "State Count",
    count(DISTINCT state)                                    AS "State Distinct"
FROM binary_sensor__safety
WHERE
    module = 'homeassistant'
    AND time >= now() - INTERVAL '100 day'
    AND time >= (SELECT max(time) FROM binary_sensor__safety) - INTERVAL '1 day'
GROUP BY "Bucket", entity_id
ORDER BY "Bucket", entity_id;

-- binary_sensor__safety [Home Assistant binary_sensor__safety] every <on-change>, bucketed [1 day] across the newest two buckets
-- part 4 of 4:
SELECT
    date_bin(INTERVAL '1 day', time + INTERVAL '480 minute') AS "Bucket",
    entity_id                                                AS "Entity Id",
    count(*)                                                 AS "Rows",
    min(time) + INTERVAL '480 minute'                        AS "Oldest",
    max(time) + INTERVAL '480 minute'                        AS "Newest",
    round(avg(value), 1)                                     AS "Value Avg",
    round(min(value), 1)                                     AS "Value Min",
    round(max(value), 1)                                     AS "Value Max",
    count(value)                                             AS "Value Count",
    count(DISTINCT value)                                    AS "Value Distinct",
    last_value(warning_group_type_str ORDER BY time)         AS "Warning Group Type Str",
    count(warning_group_type_str)                            AS "Warning Group Type Str Count",
    count(DISTINCT warning_group_type_str)                   AS "Warning Group Type Str Distinct"
FROM binary_sensor__safety
WHERE
    module = 'homeassistant'
    AND time >= now() - INTERVAL '100 day'
    AND time >= (SELECT max(time) FROM binary_sensor__safety) - INTERVAL '1 day'
GROUP BY "Bucket", entity_id
ORDER BY "Bucket", entity_id;
