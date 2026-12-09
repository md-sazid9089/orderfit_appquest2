"""Revoke a carrier UNREGISTERED notice locally.

An authenticated UNREGISTERED event ends the local entitlement. It does not
leave CANCEL_PENDING, which is the state the cancellation worker uses to call
the carrier again. A later stored notice for the same subscriber blocks an
older UNREGISTERED event. This revision follows 0038 only and does not apply
0036_mobile_sms_command.
"""

from alembic import op

revision = "0039_mobile_unregistered_local"
down_revision = "0038_mobile_unregistered_note"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS mobile.applink_note_unregistered(text)")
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
    op.execute("""
        CREATE FUNCTION mobile.applink_note_unregistered(p_subscriber text)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, mobile AS $$
            WITH candidates AS (
                SELECT s.business_id, s.activation_id
                  FROM mobile.applink_subscription AS s
                 WHERE s.state IN ('REG_PENDING', 'REGISTERED', 'TRIAL', 'TEMPORARY_BLOCKED')
                   AND s.subscriber_id IS NOT NULL
                   AND (s.subscriber_id = p_subscriber OR s.billing_address = CASE
                       WHEN p_subscriber ~ '^tel:[+]?(8801[0-9]{9})$'
                           THEN replace(p_subscriber, '+', '')
                   END)
                 LIMIT 2
            )
            UPDATE mobile.applink_subscription AS s
               SET state = 'CANCEL_PENDING',
                   reconcile_after = clock_timestamp(),
                   updated_at = clock_timestamp(),
                   confirmed_at = NULL
              FROM candidates AS c
             WHERE (SELECT count(*) FROM candidates) = 1
               AND s.business_id = c.business_id
               AND s.activation_id IS NOT DISTINCT FROM c.activation_id;
        $$;
        REVOKE ALL ON FUNCTION mobile.applink_note_unregistered(text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION mobile.applink_note_unregistered(text) TO mobile_runtime;
    """)
