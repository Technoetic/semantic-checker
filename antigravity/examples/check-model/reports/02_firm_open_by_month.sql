-- Open quantity of firm orders by the month in which they are due, and the number of parts ordered.
-- Parameter: :year
SELECT to_char(due_date, 'YYYY-MM') AS month,
       sum(qty_open) FILTER (WHERE status = 'FIRM') AS firm_open,
       count(DISTINCT part_id) AS parts
FROM sxc_demo.sales_order
WHERE due_date >= make_date(CAST(:year AS integer), 1, 1)
  AND due_date < make_date(CAST(:year AS integer) + 1, 1, 1)
GROUP BY 1
ORDER BY 1;
