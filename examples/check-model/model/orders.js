cube(`orders`, {
  title: `Sales orders`,
  sql_table: `sxc_demo.sales_order`,

  dimensions: {
    order_id: { sql: `order_id`, type: `string`, primary_key: true },
    part_id: { sql: `part_id`, type: `string` },
    due_date: { sql: `${CUBE}.due_date::timestamp`, type: `time` },
  },

  measures: {
    firm_open: {
      sql: `${CUBE}.qty_open`,
      type: `sum`,
      filters: [{ sql: `${CUBE}.status = 'FIRM'` }],
    },
    ordered_parts: { sql: `part_id`, type: `count_distinct` },
  },
});
