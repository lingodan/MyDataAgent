WITH customers AS (
  SELECT DISTINCT id AS 客户号
  FROM (
    SELECT NULLIF(TRIM(投保人客户号), '') AS id FROM dataset_0
    UNION
    SELECT NULLIF(TRIM(被保人客户号), '') AS id FROM dataset_0
  ) AS combined
  WHERE id IS NOT NULL
),
profiles AS (
  SELECT
    NULLIF(TRIM(客户号), '') AS 客户号,
    画像生成时间,
    客户基础画像,
    ROW_NUMBER() OVER (
      PARTITION BY NULLIF(TRIM(客户号), '')
      ORDER BY
        CASE WHEN NULLIF(TRIM(客户基础画像), '') IS NOT NULL THEN 0 ELSE 1 END,
        TRY_CAST(画像生成时间 AS TIMESTAMP) DESC NULLS LAST,
        画像生成时间 ASC NULLS LAST,
        客户基础画像 ASC NULLS LAST
    ) AS rn
  FROM dataset_1
)
SELECT
  c.客户号,
  p.客户基础画像
FROM customers AS c
LEFT JOIN profiles AS p
  ON p.客户号 = c.客户号
 AND p.rn = 1
ORDER BY c.客户号
