-- Everything below the item :root today. It reads the tables, not the views, and states the conditions once more, so that a
-- view that lost one of them is found.
WITH RECURSIVE line AS (
  SELECT plant, parent_no, component_no, sum(qty) AS qty
  FROM erp.bom
  WHERE alternative = 1 AND CURRENT_DATE >= valid_from AND CURRENT_DATE < coalesce(valid_to, DATE '9999-12-31')
  GROUP BY plant, parent_no, component_no
), below(plant, item_no, depth, qty) AS (
  SELECT plant, component_no, 1, qty FROM line WHERE plant || '/' || parent_no = :root
  UNION ALL
  SELECT l.plant, l.component_no, b.depth + 1, b.qty * l.qty
  FROM below b JOIN line l ON l.plant = b.plant AND l.parent_no = b.item_no
)
SELECT b.plant || '/' || b.item_no AS item_key, i.name, min(b.depth) AS min_depth, count(*) AS ways, sum(b.qty) AS qty
FROM below b JOIN erp.item i ON i.plant = b.plant AND i.item_no = b.item_no
GROUP BY b.plant, b.item_no, i.name
