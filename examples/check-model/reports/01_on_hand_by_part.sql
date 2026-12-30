-- Stock on hand of every part of one class. Consigned stock belongs to the supplier.
-- Parameter: :part_class
SELECT p.part_id,
       coalesce(sum(s.qty) FILTER (WHERE upper(btrim(s.location_id)) IN ('MAIN', 'SUB')), 0) AS on_hand
FROM sxc_demo.part AS p
LEFT JOIN sxc_demo.stock AS s ON s.part_id = p.part_id
WHERE p.part_class = :part_class
GROUP BY p.part_id
ORDER BY p.part_id;
