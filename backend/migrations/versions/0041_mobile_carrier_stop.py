"""Record a carrier STOP locally on the SMS branch.

0039 installs this function, but it also requires 0037 and 0038. This revision
follows 0040 only. An authenticated UNREGISTERED notice ends the local
entitlement and clears cancellation-worker fields, so the worker does not call
the carrier again. It does not apply 0037, 0038, or 0039.
"""

from alembic import op

revision = "0041_mobile_carrier_stop"
down_revision = "0040_mobile_sms_delivery_keep"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION mobile.applink_note_unregistered(p_subscriber text, p_stamp text)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, mobile AS $$
            WITH candidates AS (
                SELECT s.business_id, s.activation_id
                  FROM mobile.applink_subscription AS s
                 WHERE s.state IN (
                       'REG_PENDING', 'REGISTERED', 'TRIAL',
                       'TEMPORARY_BLOCKED', 'CANCEL_PENDING'
                   )
                   AND s.subscriber_id IS NOT NULL
                   AND (s.subscriber_id = p_subscriber OR s.billing_address = CASE
                       WHEN p_subscriber ~ '^tel:[+]?(8801[0-9]{9})$'
                           THEN replace(p_subscriber, '+', '')
                   END)
                   AND p_stamp ~ '^[0-9]{14}$'
                   AND NOT EXISTS (
                       SELECT 1
                         FROM mobile.applink_webhook_event AS event
                        WHERE event.kind = 'subscription_notification'
                          AND event.payload ->> 'subscriberId' = p_subscriber
                          AND CASE length(event.payload ->> 'timeStamp')
                                  WHEN 10 THEN '20' || (event.payload ->> 'timeStamp') || '00'
                                  WHEN 12 THEN '20' || (event.payload ->> 'timeStamp')
                                  ELSE event.payload ->> 'timeStamp'
                              END > p_stamp
                   )
                 LIMIT 2
            )
            UPDATE mobile.applink_subscription AS s
               SET state = 'UNREGISTERED',
                   reconcile_after = NULL,
                   cancel_claim = NULL,
                   cancel_attempted = false,
                   cancel_sms_address = NULL,
                   confirmed_at = NULL,
                   updated_at = clock_timestamp()
              FROM candidates AS c
             WHERE (SELECT count(*) FROM candidates) = 1
               AND s.business_id = c.business_id
               AND s.activation_id IS NOT DISTINCT FROM c.activation_id;
        $$;
        REVOKE ALL ON FUNCTION mobile.applink_note_unregistered(text, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION mobile.applink_note_unregistered(text, text) TO mobile_runtime;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS mobile.applink_note_unregistered(text, text)")
