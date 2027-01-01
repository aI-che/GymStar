-- Trigger 4 (docs/02 §3, docs/04 K2): a Membership receipt turns its Pending subscription
-- Active. It never recalculates dates (SP 1 does, K16) and never revives Active/Frozen/
-- Expired/Cancelled rows: the ledger keeps the money, the status is left alone. If the
-- activation would overlap another period of the member, the EXCLUDE constraint
-- member_subs_no_overlapping_period fails and the receipt INSERT rolls back with it.
CREATE OR REPLACE FUNCTION fn_activate_sub_on_payment() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    UPDATE member_subscriptions
       SET status = 'Active'
     WHERE subscription_id = NEW.subscription_id
       AND status = 'Pending';
    RETURN NULL;  -- AFTER ROW trigger: the return value is ignored
END
$$;

CREATE TRIGGER trg_activate_sub_on_payment
AFTER INSERT ON payments_and_pos
FOR EACH ROW
WHEN (NEW.transaction_type = 'Membership')
EXECUTE FUNCTION fn_activate_sub_on_payment();
