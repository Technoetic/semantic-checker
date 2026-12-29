-- The stock of every plant and item class, over all storage places.
SELECT i.plant, i.item_class, sum(s.qty) AS on_hand
FROM erp.item i LEFT JOIN erp.stock s ON s.plant = i.plant AND s.item_no = i.item_no
GROUP BY i.plant, i.item_class
