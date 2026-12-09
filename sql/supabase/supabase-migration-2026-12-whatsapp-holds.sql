-- ================================================================
-- LILY SERVICE — WHATSAPP HOLDS (2026-12)
-- Supabase → SQL Editor → paste all → Run. Safe while the shop is live.
-- Run AFTER supabase-migration-2026-11-blocks-capacity.sql.
-- Idempotent: running it twice is harmless.
-- ================================================================
--
-- What it adds:
--   1. public.booking_holds: temporary holds created by the WhatsApp bot.
--      An active hold blocks its slot on WhatsApp AND on the website.
--   2. bookings.source / hold_id / preferred_time.
--   3. public.slot_status(): the ONE rule set. The booking trigger, the
--      hold functions and the bot all call it.
--   4. enforce_booking_integrity() rewritten on top of slot_status().
--      Same rules, same exception messages (the order webhook and
--      booking_rejections depend on them), plus active holds.
--   5. Hold functions for the bot (SECURITY DEFINER, bot + service role only):
--      create_booking_hold, upgrade_booking_hold, release_booking_hold, get_booking_hold.
--   6. A paid booking that carries its hold id converts the hold, and the bot
--      is told with NOTIFY 'hold_converted'.
--   7. booking_slots view also lists active holds, so the product page and
--      cart pick them up with NO theme change.
--
-- Website behaviour is unchanged when there are no holds.
-- CHECK queries and UNDO are at the bottom.
-- ================================================================


-- 1. Holds table ---------------------------------------------------
CREATE TABLE IF NOT EXISTS public.booking_holds (
  id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  product_id           TEXT NOT NULL REFERENCES public.products(id) ON UPDATE CASCADE ON DELETE CASCADE,
  booking_date         DATE NOT NULL,
  slot                 TEXT NOT NULL CHECK (slot IN ('morning', 'evening')),
  conversation_id      UUID,
  customer_phone       TEXT,
  hold_type            TEXT NOT NULL CHECK (hold_type IN ('soft', 'payment')),
  status               TEXT NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'converted', 'expired', 'released')),
  capacity_override    BOOLEAN NOT NULL DEFAULT FALSE,
  expires_at           TIMESTAMPTZ NOT NULL,
  converted_booking_id UUID,
  idempotency_key      TEXT UNIQUE,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_booking_holds_active
  ON public.booking_holds (booking_date, slot)
  WHERE status = 'active';

-- Service connection only: RLS on, no policies, no anon/authenticated rights.
ALTER TABLE public.booking_holds ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.booking_holds FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.booking_holds TO service_role;


-- 2. Bookings: where it came from, which hold it converts, preferred time ----
ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS source TEXT DEFAULT 'website';
ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS hold_id UUID;
ALTER TABLE public.bookings ADD COLUMN IF NOT EXISTS preferred_time TEXT;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'bookings_source_check') THEN
    ALTER TABLE public.bookings
      ADD CONSTRAINT bookings_source_check CHECK (source IN ('website', 'whatsapp', 'manual'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'bookings_hold_id_fkey') THEN
    ALTER TABLE public.bookings
      ADD CONSTRAINT bookings_hold_id_fkey
      FOREIGN KEY (hold_id) REFERENCES public.booking_holds(id) ON DELETE SET NULL;
  END IF;
END $$;


-- 3. slot_status(): the one rule set --------------------------------
-- Order: not_bookable → past → under_24h → blocked → package_booked →
--        linked_booked → period_full → available.
-- Active hold = status 'active' AND expires_at > now().
-- p_exclude_hold     : the hold a booking converts (ignored in every check).
-- p_exclude_booking  : the booking being updated (trigger, UPDATE).
-- p_check_active     : the bot also refuses inactive products; the trigger
--                      passes FALSE to keep today's website behaviour.
-- Callers that act on the result must hold the (date, slot) advisory lock.
CREATE OR REPLACE FUNCTION public.slot_status(
  p_product             TEXT,
  p_date                DATE,
  p_slot                TEXT,
  p_exclude_hold        UUID    DEFAULT NULL,
  p_allow_over_capacity BOOLEAN DEFAULT FALSE,
  p_check_active        BOOLEAN DEFAULT TRUE,
  p_exclude_booking     UUID    DEFAULT NULL
)
RETURNS TEXT
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_linked   TEXT;
  v_bookable BOOLEAN;
  v_active   BOOLEAN;
  v_found    BOOLEAN;
  v_start    TIMESTAMPTZ;
  v_places   INTEGER;
BEGIN
  IF p_slot IS NULL OR p_slot NOT IN ('morning', 'evening') OR p_date IS NULL THEN
    RETURN 'not_bookable';
  END IF;

  SELECT linked_product_id, is_bookable, is_active
  INTO v_linked, v_bookable, v_active
  FROM public.products
  WHERE id = p_product;
  v_found := FOUND;

  IF v_bookable IS FALSE THEN
    RETURN 'not_bookable';
  END IF;
  IF p_check_active AND (NOT v_found OR v_active IS NOT TRUE) THEN
    RETURN 'not_bookable';
  END IF;

  IF p_date < (NOW() AT TIME ZONE 'Asia/Kuwait')::date THEN
    RETURN 'past';
  END IF;

  v_start := ((p_date + CASE p_slot WHEN 'morning' THEN time '06:30' ELSE time '14:30' END)
              AT TIME ZONE 'Asia/Kuwait');
  IF v_start < NOW() + INTERVAL '24 hours' THEN
    RETURN 'under_24h';
  END IF;

  -- Admin block: whole slot, this package, or its linked stand.
  IF EXISTS (
    SELECT 1 FROM public.blocked_slots
    WHERE block_date = p_date
      AND (slot IS NULL OR slot = 'all' OR slot = p_slot)
      AND (product_id IS NULL
           OR product_id = p_product
           OR (v_linked IS NOT NULL AND product_id = v_linked))
  ) THEN
    RETURN 'blocked';
  END IF;

  -- Same package: booking or active hold.
  IF EXISTS (
    SELECT 1 FROM public.bookings
    WHERE product_id = p_product AND booking_date = p_date AND slot = p_slot
      AND is_active = TRUE
      AND (p_exclude_booking IS NULL OR id <> p_exclude_booking)
  ) OR EXISTS (
    SELECT 1 FROM public.booking_holds
    WHERE product_id = p_product AND booking_date = p_date AND slot = p_slot
      AND status = 'active' AND expires_at > NOW()
      AND (p_exclude_hold IS NULL OR id <> p_exclude_hold)
  ) THEN
    RETURN 'package_booked';
  END IF;

  -- Linked stand (Naseem ↔ Dafwa): booking or active hold.
  IF v_linked IS NOT NULL AND (
    EXISTS (
      SELECT 1 FROM public.bookings
      WHERE product_id = v_linked AND booking_date = p_date AND slot = p_slot
        AND is_active = TRUE
        AND (p_exclude_booking IS NULL OR id <> p_exclude_booking)
    ) OR EXISTS (
      SELECT 1 FROM public.booking_holds
      WHERE product_id = v_linked AND booking_date = p_date AND slot = p_slot
        AND status = 'active' AND expires_at > NOW()
        AND (p_exclude_hold IS NULL OR id <> p_exclude_hold)
    )
  ) THEN
    RETURN 'linked_booked';
  END IF;

  -- Capacity: 2 places. Bookings + package blocks + active holds.
  -- A Naseem/Dafwa pair is one place; a package with a booking and a block is one place.
  IF NOT p_allow_over_capacity THEN
    SELECT COUNT(DISTINCT u.place) INTO v_places
    FROM (
      SELECT COALESCE(LEAST(p.id, p.linked_product_id), b.product_id) AS place
      FROM public.bookings b
      LEFT JOIN public.products p ON p.id = b.product_id
      WHERE b.booking_date = p_date AND b.slot = p_slot AND b.is_active = TRUE
        AND (p_exclude_booking IS NULL OR b.id <> p_exclude_booking)

      UNION ALL

      SELECT COALESCE(LEAST(p.id, p.linked_product_id), bs.product_id)
      FROM public.blocked_slots bs
      LEFT JOIN public.products p ON p.id = bs.product_id
      WHERE bs.block_date = p_date
        AND bs.product_id IS NOT NULL
        AND (bs.slot IS NULL OR bs.slot = 'all' OR bs.slot = p_slot)

      UNION ALL

      SELECT COALESCE(LEAST(p.id, p.linked_product_id), h.product_id)
      FROM public.booking_holds h
      LEFT JOIN public.products p ON p.id = h.product_id
      WHERE h.booking_date = p_date AND h.slot = p_slot
        AND h.status = 'active' AND h.expires_at > NOW()
        AND (p_exclude_hold IS NULL OR h.id <> p_exclude_hold)
    ) u;

    IF v_places >= 2 THEN
      RETURN 'period_full';
    END IF;
  END IF;

  RETURN 'available';
END;
$$;


-- 4. Booking trigger on top of slot_status() ------------------------
-- Same early returns and the same exception messages as 2026-11.
-- A booking with hold_id (WhatsApp payment) ignores its own hold, and may use
-- the hold's owner-approved capacity override. The hold must match the
-- booking's product, date and slot and not be released/converted; otherwise
-- hold_id is cleared and the booking is checked like any website order.
CREATE OR REPLACE FUNCTION public.enforce_booking_integrity()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
  v_override BOOLEAN := FALSE;
  v_status   TEXT;
BEGIN
  IF NEW.is_active IS NOT TRUE THEN
    RETURN NEW;
  END IF;

  -- Editing an active booking without moving it (notes, customer, delivery fields)
  IF TG_OP = 'UPDATE'
     AND OLD.is_active IS TRUE
     AND NEW.product_id   = OLD.product_id
     AND NEW.booking_date = OLD.booking_date
     AND NEW.slot         = OLD.slot
  THEN
    RETURN NEW;
  END IF;

  PERFORM pg_advisory_xact_lock(hashtextextended(NEW.booking_date::text || '|' || NEW.slot, 0));

  IF NEW.hold_id IS NOT NULL THEN
    SELECT h.capacity_override INTO v_override
    FROM public.booking_holds h
    WHERE h.id = NEW.hold_id
      AND h.product_id = NEW.product_id
      AND h.booking_date = NEW.booking_date
      AND h.slot = NEW.slot
      AND h.status IN ('active', 'expired');
    IF NOT FOUND THEN
      NEW.hold_id := NULL;
      v_override := FALSE;
    END IF;
  END IF;

  v_status := public.slot_status(
    NEW.product_id, NEW.booking_date, NEW.slot,
    NEW.hold_id, COALESCE(v_override, FALSE), FALSE,
    CASE WHEN TG_OP = 'UPDATE' THEN NEW.id END
  );

  CASE v_status
    WHEN 'available'      THEN RETURN NEW;
    WHEN 'not_bookable'   THEN RAISE EXCEPTION 'This product is an add-on and cannot be booked for a slot';
    WHEN 'past'           THEN RAISE EXCEPTION 'Past-date bookings are not allowed';
    WHEN 'under_24h'      THEN RAISE EXCEPTION 'Bookings must be at least 24 hours in advance';
    WHEN 'blocked'        THEN RAISE EXCEPTION 'This slot is blocked by the admin';
    WHEN 'package_booked' THEN RAISE EXCEPTION 'This product is already booked for that date and slot';
    WHEN 'linked_booked'  THEN RAISE EXCEPTION 'Linked product is already booked for that date and slot';
    WHEN 'period_full'    THEN RAISE EXCEPTION 'This slot has reached the daily capacity of 2 bookings';
    ELSE RAISE EXCEPTION 'Unexpected slot status: %', v_status;
  END CASE;
END;
$$;

DROP TRIGGER IF EXISTS trg_enforce_booking_integrity ON public.bookings;
CREATE TRIGGER trg_enforce_booking_integrity
BEFORE INSERT OR UPDATE ON public.bookings
FOR EACH ROW
EXECUTE FUNCTION public.enforce_booking_integrity();


-- 5. Hold conversion: a booking with hold_id converts that hold -----
CREATE OR REPLACE FUNCTION public.convert_booking_hold()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  IF NEW.hold_id IS NOT NULL AND NEW.is_active IS TRUE THEN
    UPDATE public.booking_holds
    SET status = 'converted', converted_booking_id = NEW.id, updated_at = NOW()
    WHERE id = NEW.hold_id AND status IN ('active', 'expired');
  END IF;
  RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_convert_booking_hold ON public.bookings;
CREATE TRIGGER trg_convert_booking_hold
AFTER INSERT ON public.bookings
FOR EACH ROW
EXECUTE FUNCTION public.convert_booking_hold();

-- Tell the bot (LISTEN hold_converted). Delivered on commit only.
CREATE OR REPLACE FUNCTION public.notify_hold_converted()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
  PERFORM pg_notify(
    'hold_converted',
    json_build_object('hold_id', NEW.id, 'booking_id', NEW.converted_booking_id)::text
  );
  RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_notify_hold_converted ON public.booking_holds;
CREATE TRIGGER trg_notify_hold_converted
AFTER UPDATE OF status ON public.booking_holds
FOR EACH ROW
WHEN (NEW.status = 'converted' AND OLD.status IS DISTINCT FROM 'converted')
EXECUTE FUNCTION public.notify_hold_converted();

-- Open product pages refresh when a hold appears or ends.
DROP TRIGGER IF EXISTS trg_ping_booking_holds ON public.booking_holds;
CREATE TRIGGER trg_ping_booking_holds
AFTER INSERT OR UPDATE OR DELETE ON public.booking_holds
FOR EACH STATEMENT EXECUTE FUNCTION public.bump_availability_ping();


-- 6. Hold functions for the bot -------------------------------------
-- Returns {status: 'held', hold_id, expires_at} or {status: <slot_status>}.
-- p_override allows only a 3rd place (period_full); every other rule still applies.
CREATE OR REPLACE FUNCTION public.create_booking_hold(
  p_product         TEXT,
  p_date            DATE,
  p_slot            TEXT,
  p_conversation    UUID,
  p_phone           TEXT,
  p_type            TEXT,
  p_minutes         INTEGER,
  p_override        BOOLEAN DEFAULT FALSE,
  p_idempotency_key TEXT    DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_hold   public.booking_holds%ROWTYPE;
  v_status TEXT;
BEGIN
  IF p_type NOT IN ('soft', 'payment') THEN
    RAISE EXCEPTION 'hold type must be soft or payment';
  END IF;
  IF p_minutes IS NULL OR p_minutes < 1 OR p_minutes > 1440 THEN
    RAISE EXCEPTION 'hold minutes must be between 1 and 1440';
  END IF;
  IF p_slot NOT IN ('morning', 'evening') THEN
    RETURN jsonb_build_object('status', 'not_bookable');
  END IF;

  PERFORM pg_advisory_xact_lock(hashtextextended(p_date::text || '|' || p_slot, 0));

  IF p_idempotency_key IS NOT NULL THEN
    SELECT * INTO v_hold FROM public.booking_holds WHERE idempotency_key = p_idempotency_key;
    IF FOUND THEN
      IF v_hold.status = 'active' AND v_hold.expires_at > NOW() THEN
        RETURN jsonb_build_object('status', 'held', 'hold_id', v_hold.id, 'expires_at', v_hold.expires_at);
      END IF;
      RETURN jsonb_build_object('status', 'idempotency_key_used', 'hold_id', v_hold.id);
    END IF;
  END IF;

  v_status := public.slot_status(p_product, p_date, p_slot, NULL, COALESCE(p_override, FALSE), TRUE, NULL);
  IF v_status <> 'available' THEN
    RETURN jsonb_build_object('status', v_status);
  END IF;

  INSERT INTO public.booking_holds (
    product_id, booking_date, slot, conversation_id, customer_phone,
    hold_type, capacity_override, expires_at, idempotency_key
  ) VALUES (
    p_product, p_date, p_slot, p_conversation, p_phone,
    p_type, COALESCE(p_override, FALSE), NOW() + make_interval(mins => p_minutes), p_idempotency_key
  )
  RETURNING * INTO v_hold;

  RETURN jsonb_build_object('status', 'held', 'hold_id', v_hold.id, 'expires_at', v_hold.expires_at);
END;
$$;

-- Soft → payment (or extend) in one transaction; the slot is never free in between.
CREATE OR REPLACE FUNCTION public.upgrade_booking_hold(
  p_hold    UUID,
  p_type    TEXT,
  p_minutes INTEGER
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_hold public.booking_holds%ROWTYPE;
BEGIN
  IF p_type NOT IN ('soft', 'payment') THEN
    RAISE EXCEPTION 'hold type must be soft or payment';
  END IF;
  IF p_minutes IS NULL OR p_minutes < 1 OR p_minutes > 1440 THEN
    RAISE EXCEPTION 'hold minutes must be between 1 and 1440';
  END IF;

  SELECT * INTO v_hold FROM public.booking_holds WHERE id = p_hold;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('status', 'not_active', 'hold_id', p_hold);
  END IF;

  PERFORM pg_advisory_xact_lock(hashtextextended(v_hold.booking_date::text || '|' || v_hold.slot, 0));

  UPDATE public.booking_holds
  SET hold_type = p_type, expires_at = NOW() + make_interval(mins => p_minutes), updated_at = NOW()
  WHERE id = p_hold AND status = 'active' AND expires_at > NOW()
  RETURNING * INTO v_hold;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('status', 'not_active', 'hold_id', p_hold);
  END IF;
  RETURN jsonb_build_object('status', 'held', 'hold_id', v_hold.id, 'expires_at', v_hold.expires_at);
END;
$$;

-- Ends an active hold as 'released' or 'expired'. A converted hold is never changed.
CREATE OR REPLACE FUNCTION public.release_booking_hold(p_hold UUID, p_status TEXT)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_status TEXT;
BEGIN
  IF p_status NOT IN ('released', 'expired') THEN
    RAISE EXCEPTION 'release status must be released or expired';
  END IF;

  UPDATE public.booking_holds
  SET status = p_status, updated_at = NOW()
  WHERE id = p_hold AND status = 'active'
  RETURNING status INTO v_status;

  IF NOT FOUND THEN
    SELECT status INTO v_status FROM public.booking_holds WHERE id = p_hold;
  END IF;
  RETURN jsonb_build_object('status', COALESCE(v_status, 'not_found'));
END;
$$;

-- Hold state only (no booking or customer data). An active hold past its
-- expiry is reported as 'expired'.
CREATE OR REPLACE FUNCTION public.get_booking_hold(p_hold UUID)
RETURNS JSONB
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
  SELECT jsonb_build_object(
    'hold_id', h.id,
    'status', CASE WHEN h.status = 'active' AND h.expires_at <= NOW() THEN 'expired' ELSE h.status END,
    'hold_type', h.hold_type,
    'expires_at', h.expires_at,
    'converted_booking_id', h.converted_booking_id
  )
  FROM public.booking_holds h
  WHERE h.id = p_hold;
$$;


-- 7. booking_slots view: + active holds (priority 2) ----------------
-- Same 4 columns. Each row = one place used. A Naseem/Dafwa pair counts as one.
CREATE OR REPLACE VIEW public.booking_slots AS
WITH occupancy AS (
  -- real bookings
  SELECT b.product_id, b.booking_date, b.slot, 0 AS priority
  FROM public.bookings b
  WHERE b.is_active = TRUE

  UNION ALL

  -- manual blocks on one package ('all' / NULL slot = both slots)
  SELECT bs.product_id, bs.block_date AS booking_date, s.slot, 1 AS priority
  FROM public.blocked_slots bs
  CROSS JOIN (VALUES ('morning'::text), ('evening'::text)) AS s(slot)
  WHERE bs.product_id IS NOT NULL
    AND (bs.slot IS NULL OR bs.slot = 'all' OR bs.slot = s.slot)

  UNION ALL

  -- active WhatsApp holds
  SELECT h.product_id, h.booking_date, h.slot, 2 AS priority
  FROM public.booking_holds h
  WHERE h.status = 'active' AND h.expires_at > NOW()
)
SELECT DISTINCT ON (o.booking_date, o.slot, COALESCE(LEAST(p.id, p.linked_product_id), o.product_id))
  o.product_id,
  o.booking_date,
  o.slot,
  TRUE AS is_active
FROM occupancy o
LEFT JOIN public.products p ON p.id = o.product_id
ORDER BY o.booking_date, o.slot, COALESCE(LEAST(p.id, p.linked_product_id), o.product_id), o.priority;

GRANT SELECT ON public.booking_slots TO anon, authenticated;


-- 8. Who may call what ----------------------------------------------
REVOKE ALL ON FUNCTION public.slot_status(TEXT, DATE, TEXT, UUID, BOOLEAN, BOOLEAN, UUID) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.create_booking_hold(TEXT, DATE, TEXT, UUID, TEXT, TEXT, INTEGER, BOOLEAN, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.upgrade_booking_hold(UUID, TEXT, INTEGER) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.release_booking_hold(UUID, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.get_booking_hold(UUID) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.convert_booking_hold() FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.slot_status(TEXT, DATE, TEXT, UUID, BOOLEAN, BOOLEAN, UUID) TO service_role;
GRANT EXECUTE ON FUNCTION public.create_booking_hold(TEXT, DATE, TEXT, UUID, TEXT, TEXT, INTEGER, BOOLEAN, TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.upgrade_booking_hold(UUID, TEXT, INTEGER) TO service_role;
GRANT EXECUTE ON FUNCTION public.release_booking_hold(UUID, TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION public.get_booking_hold(UUID) TO service_role;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lily_bot') THEN
    GRANT EXECUTE ON FUNCTION public.slot_status(TEXT, DATE, TEXT, UUID, BOOLEAN, BOOLEAN, UUID) TO lily_bot;
    GRANT EXECUTE ON FUNCTION public.create_booking_hold(TEXT, DATE, TEXT, UUID, TEXT, TEXT, INTEGER, BOOLEAN, TEXT) TO lily_bot;
    GRANT EXECUTE ON FUNCTION public.upgrade_booking_hold(UUID, TEXT, INTEGER) TO lily_bot;
    GRANT EXECUTE ON FUNCTION public.release_booking_hold(UUID, TEXT) TO lily_bot;
    GRANT EXECUTE ON FUNCTION public.get_booking_hold(UUID) TO lily_bot;
  END IF;
END $$;


-- ================================================================
-- CHECK 1: the trigger now uses slot_status (expect 1 row).
-- SELECT proname FROM pg_proc WHERE proname = 'enforce_booking_integrity'
--   AND prosrc LIKE '%slot_status%';
--
-- CHECK 2: a hold on Naseem blocks Dafwa (run in a transaction, then ROLLBACK).
-- BEGIN;
-- SELECT public.create_booking_hold(
--   (SELECT id FROM products WHERE shopify_product_id = '8811194548421'),
--   (NOW() AT TIME ZONE 'Asia/Kuwait')::date + 30, 'evening', NULL, NULL, 'soft', 60);
-- SELECT public.slot_status(
--   (SELECT id FROM products WHERE shopify_product_id = '8811194319045'),
--   (NOW() AT TIME ZONE 'Asia/Kuwait')::date + 30, 'evening');      -- expect linked_booked
-- SELECT * FROM booking_slots
--   WHERE booking_date = (NOW() AT TIME ZONE 'Asia/Kuwait')::date + 30;  -- expect the hold row
-- ROLLBACK;
--
-- CHECK 3: active holds right now.
-- SELECT product_id, booking_date, slot, hold_type, expires_at
-- FROM booking_holds WHERE status = 'active' AND expires_at > NOW() ORDER BY booking_date;
-- ================================================================

-- ================================================================
-- UNDO (only to go back to the 2026-11 behaviour; deletes all holds):
-- 1) Re-run supabase-migration-2026-11-blocks-capacity.sql (view + trigger function).
-- 2) Run:
-- DROP TRIGGER IF EXISTS trg_convert_booking_hold ON public.bookings;
-- DROP FUNCTION IF EXISTS public.convert_booking_hold();
-- DROP FUNCTION IF EXISTS public.create_booking_hold(TEXT, DATE, TEXT, UUID, TEXT, TEXT, INTEGER, BOOLEAN, TEXT);
-- DROP FUNCTION IF EXISTS public.upgrade_booking_hold(UUID, TEXT, INTEGER);
-- DROP FUNCTION IF EXISTS public.release_booking_hold(UUID, TEXT);
-- DROP FUNCTION IF EXISTS public.get_booking_hold(UUID);
-- DROP FUNCTION IF EXISTS public.slot_status(TEXT, DATE, TEXT, UUID, BOOLEAN, BOOLEAN, UUID);
-- ALTER TABLE public.bookings DROP CONSTRAINT IF EXISTS bookings_hold_id_fkey;
-- DROP TABLE IF EXISTS public.booking_holds;   -- also drops its triggers
-- (bookings.source / hold_id / preferred_time can stay; they are unused without holds.)
-- ================================================================
