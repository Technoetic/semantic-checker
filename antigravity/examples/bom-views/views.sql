-- What crosscheck.toml reads. An entity is one table or view: it has no filter for lines, and its key joins to one column. Both
-- belong into a view, which the owner of the tables creates and semantic-crosscheck only reads. With security_invoker the rights
-- of the role that reads the view count, not those of its owner.

-- One key out of plant and item number. The separator must not occur in a plant, otherwise two items could get the same key;
-- build counts such keys (node_key:item).
CREATE VIEW erp.v_item WITH (security_invoker = true) AS
SELECT plant || '/' || item_no AS item_key, plant, item_class, name
FROM erp.item;

-- The lines that are used today: no alternatives, and only what is valid.
CREATE VIEW erp.v_bom WITH (security_invoker = true) AS
SELECT plant || '/' || parent_no AS parent_key, plant || '/' || component_no AS child_key, line_no, qty
FROM erp.bom
WHERE alternative = 1
  AND valid_from <= CURRENT_DATE AND (valid_to IS NULL OR valid_to > CURRENT_DATE);

CREATE VIEW erp.v_stock WITH (security_invoker = true) AS
SELECT plant || '/' || item_no AS item_key, place, qty
FROM erp.stock;
