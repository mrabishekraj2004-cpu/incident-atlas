"""Add restricted runtime pruning for expired pilot data.

Revision ID: 0006_runtime_pilot_pruning
Revises: 0005_authenticated_pilot
Create Date: 2026-11-29
"""

from alembic import op

revision = "0006_runtime_pilot_pruning"
down_revision = "0005_authenticated_pilot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_pilot_evidence_workspace_expires",
        "pilot_evidence",
        ["workspace_id", "expires_at"],
    )
    op.create_index(
        "ix_pilot_report_workspace_expires",
        "pilot_reports",
        ["workspace_id", "expires_at"],
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.prune_expired_pilot_data(retention_days integer)
        RETURNS jsonb
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            v_now timestamptz := clock_timestamp();
            report_count integer := 0;
            snapshot_count integer := 0;
            evidence_count integer := 0;
            batch_count integer := 0;
            audit_count integer := 0;
            token_count integer := 0;
        BEGIN
            IF retention_days IS NULL OR retention_days < 7 OR retention_days > 365 THEN
                RAISE EXCEPTION 'retention_days must be between 7 and 365'
                    USING ERRCODE = '22023';
            END IF;

            DELETE FROM public.pilot_reports WHERE expires_at < v_now;
            GET DIAGNOSTICS report_count = ROW_COUNT;

            DELETE FROM public.pilot_snapshots WHERE expires_at < v_now;
            GET DIAGNOSTICS snapshot_count = ROW_COUNT;

            DELETE FROM public.pilot_evidence WHERE expires_at < v_now;
            GET DIAGNOSTICS evidence_count = ROW_COUNT;

            DELETE FROM public.pilot_ingest_batches
            WHERE created_at < v_now - make_interval(days => retention_days);
            GET DIAGNOSTICS batch_count = ROW_COUNT;

            DELETE FROM public.pilot_audit_events
            WHERE occurred_at < v_now - interval '365 days';
            GET DIAGNOSTICS audit_count = ROW_COUNT;

            DELETE FROM public.pilot_ingest_tokens WHERE expires_at < v_now;
            GET DIAGNOSTICS token_count = ROW_COUNT;

            RETURN jsonb_build_object(
                'reports', report_count,
                'snapshots', snapshot_count,
                'evidence', evidence_count,
                'ingest_batches', batch_count,
                'audit_events', audit_count,
                'ingest_tokens', token_count
            );
        END;
        $function$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.prune_expired_pilot_data(integer) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.prune_expired_pilot_data(integer)")
    op.drop_index("ix_pilot_report_workspace_expires", table_name="pilot_reports")
    op.drop_index("ix_pilot_evidence_workspace_expires", table_name="pilot_evidence")
