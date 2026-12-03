# Sample internal data (SYNTHETIC)

`SAMPLE_support_tickets.csv` is **synthetic demo data**. It was generated with a fixed random seed to
show the internal-upload workflow (CSV/Excel/PDF/text -> internal records -> internal signals).
It is NOT real data from any company.

When it is uploaded, every record it creates is stored with `is_sample_input = true` and a title
starting with `[SAMPLE DATA]`. The analysis and the Monday brief therefore always show it as sample data.

Columns: ticket_date, channel, product_category, issue_theme, rating (1-5), resolved.
