-- DEV ONLY: sample products so the bot has something to read locally.
-- ids and Shopify ids are the real ones (live products export, 2026-12-06).
INSERT INTO public.products (id, name, shopify_product_id, is_active, is_bookable) VALUES
  ('product-8811194548421',  'ستاند نسيم',        '8811194548421', TRUE, TRUE),
  ('product-8811194319045',   'ستاند دفوه',        '8811194319045', TRUE, TRUE),
  ('product-8811192189125',     'ضيافة ليلي كيك',     '8811192189125', TRUE, TRUE),
  ('new-product',     'ضيافة الآيس كريم',   '8845178962117', TRUE, TRUE),
  ('product-8811191468229',   'ضيافة موج',         '8811191468229', TRUE, TRUE),
  ('product-8810741563589',   'ضيافة الورد',        '8810741563589', TRUE, TRUE),
  ('product-8811195007173', 'ستاند توزيعات',      '8811195007173', TRUE, TRUE)
ON CONFLICT (id) DO NOTHING;

UPDATE public.products SET linked_product_id = 'product-8811194319045'  WHERE id = 'product-8811194548421';
UPDATE public.products SET linked_product_id = 'product-8811194548421' WHERE id = 'product-8811194319045';
