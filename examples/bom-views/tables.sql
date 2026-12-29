-- Synthetic tables of a made-up ERP system (invented names and values). Run this file, then views.sql, as the role that owns
-- the schema erp (docs/setup-roles.sql with -v source_schema=erp).
--
-- Three things keep these tables from being read directly: the items are numbered per plant (item 1000 of plant P1 is a pump,
-- item 1000 of plant P2 a fan), the lines have validity dates, and some lines are only an alternative to another one.

CREATE TABLE erp.item (
  plant text NOT NULL,
  item_no text NOT NULL,
  item_class text NOT NULL,
  name text NOT NULL,
  PRIMARY KEY (plant, item_no)
);

CREATE TABLE erp.bom (
  plant text NOT NULL,
  parent_no text NOT NULL,
  line_no integer NOT NULL,
  component_no text NOT NULL,
  alternative integer NOT NULL,          -- 1 is the line that is used, 2 what may replace it
  qty numeric(12,3) NOT NULL,
  valid_from date NOT NULL,              -- the first day on which the line is valid
  valid_to date,                         -- the first day on which it is no longer valid
  PRIMARY KEY (plant, parent_no, line_no),
  FOREIGN KEY (plant, parent_no) REFERENCES erp.item,
  FOREIGN KEY (plant, component_no) REFERENCES erp.item
);

CREATE TABLE erp.stock (
  plant text NOT NULL,
  item_no text NOT NULL,
  place text NOT NULL,
  qty numeric(12,3) NOT NULL,
  PRIMARY KEY (plant, item_no, place),
  FOREIGN KEY (plant, item_no) REFERENCES erp.item
);

INSERT INTO erp.item VALUES
  ('P1', '1000', 'PRODUCT', 'Pump'),
  ('P1', '1100', 'ASSEMBLY', 'Motor'),
  ('P1', '1200', 'ASSEMBLY', 'Housing'),
  ('P1', '2000', 'PART', 'Shaft'),
  ('P1', '2100', 'PART', 'Bearing'),
  ('P1', '2101', 'PART', 'Bearing, stainless'),
  ('P1', '2200', 'PART', 'Seal of 2024'),
  ('P1', '2201', 'PART', 'Seal of 2025'),
  ('P1', '2202', 'PART', 'Seal of the next century'),
  ('P1', '2300', 'PART', 'Screw'),
  ('P2', '1000', 'PRODUCT', 'Fan'),
  ('P2', '1100', 'ASSEMBLY', 'Rotor'),
  ('P2', '2000', 'PART', 'Blade'),
  ('P2', '2100', 'PART', 'Hub');

INSERT INTO erp.bom VALUES
  ('P1', '1000', 10, '1100', 1, 1, '2024-01-01', NULL),
  ('P1', '1000', 20, '1200', 1, 1, '2024-01-01', NULL),
  ('P1', '1000', 30, '2300', 1, 4, '2024-01-01', NULL),
  ('P1', '1100', 10, '2000', 1, 1, '2024-01-01', NULL),
  ('P1', '1100', 20, '2100', 1, 2, '2024-01-01', NULL),
  ('P1', '1100', 21, '2101', 2, 2, '2024-01-01', NULL),            -- the alternative to line 20
  ('P1', '1200', 10, '2200', 1, 1, '2024-01-01', '2025-07-01'),    -- replaced by line 11
  ('P1', '1200', 11, '2201', 1, 2, '2025-07-01', NULL),
  ('P1', '1200', 12, '2202', 1, 1, '2100-01-01', NULL),            -- not valid yet
  ('P1', '1200', 20, '2300', 1, 6, '2024-01-01', NULL),
  ('P1', '1200', 30, '2100', 1, 1, '2024-01-01', NULL),            -- the pump has bearings in the motor and in the housing
  ('P2', '1000', 10, '1100', 1, 1, '2024-01-01', NULL),
  ('P2', '1000', 20, '2100', 1, 2, '2024-01-01', NULL),
  ('P2', '1100', 10, '2000', 1, 3, '2024-01-01', NULL),
  ('P2', '1100', 20, '2100', 1, 1, '2024-01-01', NULL);

INSERT INTO erp.stock VALUES
  ('P1', '1000', 'MAIN', 3),
  ('P1', '1100', 'MAIN', 5),
  ('P1', '2000', 'MAIN', 40),
  ('P1', '2100', 'MAIN', 120),
  ('P1', '2100', 'SUB', 15),
  ('P1', '2200', 'MAIN', 7),
  ('P1', '2201', 'MAIN', 60),
  ('P1', '2300', 'MAIN', 900),
  ('P1', '2300', 'SUB', 250),
  ('P2', '1000', 'MAIN', 2),
  ('P2', '2000', 'MAIN', 90),
  ('P2', '2100', 'MAIN', 30);
