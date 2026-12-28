from batten.postgres import Grant, Migration

MIGRATION = Migration(
    4,
    (
        """
        CREATE TABLE {schema}.sign_in_issuers (
            application text COLLATE "C" NOT NULL,
            issuer text COLLATE "C" NOT NULL,
            client_id text COLLATE "C" NOT NULL,
            first_sign_in_at timestamptz NOT NULL,
            allowed_roles text[] NOT NULL,
            removed_at timestamptz,
            PRIMARY KEY (application, issuer)
        )
        """,
        """
        CREATE TABLE {schema}.sign_in_attempts (
            application text COLLATE "C" NOT NULL,
            state_hash text COLLATE "C" NOT NULL,
            issuer text COLLATE "C" NOT NULL,
            nonce text NOT NULL,
            verifier text NOT NULL,
            return_path text NOT NULL,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (application, state_hash),
            FOREIGN KEY (application, issuer) REFERENCES {schema}.sign_in_issuers
        )
        """,
        """
        CREATE TABLE {schema}.sign_in_sessions (
            application text COLLATE "C" NOT NULL,
            session_hash text COLLATE "C" NOT NULL,
            issuer text COLLATE "C" NOT NULL,
            subject text COLLATE "C" NOT NULL,
            email text,
            email_verified boolean NOT NULL,
            groups text[] NOT NULL,
            created_at timestamptz NOT NULL,
            last_seen timestamptz NOT NULL,
            idle_expires_at timestamptz NOT NULL,
            absolute_expires_at timestamptz NOT NULL,
            ended_at timestamptz,
            ended_reason text,
            encrypted_renewal_key bytea,
            renewal_key_version text,
            initial_nonce_hash text COLLATE "C",
            generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
            renewal_state text NOT NULL CHECK (renewal_state IN ('ready', 'claimed', 'uncertain', 'ended')),
            claim_owner text COLLATE "C",
            claim_until timestamptz,
            PRIMARY KEY (application, session_hash),
            FOREIGN KEY (application, issuer) REFERENCES {schema}.sign_in_issuers,
            CHECK ((ended_at IS NULL) = (ended_reason IS NULL)),
            CHECK ((encrypted_renewal_key IS NULL) = (renewal_key_version IS NULL)),
            CHECK ((encrypted_renewal_key IS NULL) = (initial_nonce_hash IS NULL)),
            CHECK ((renewal_state = 'claimed') = (claim_owner IS NOT NULL AND claim_until IS NOT NULL)),
            CHECK ((claim_owner IS NULL) = (claim_until IS NULL)),
            CHECK (renewal_state NOT IN ('claimed', 'uncertain') OR encrypted_renewal_key IS NOT NULL),
            CHECK (ended_at IS NULL OR (encrypted_renewal_key IS NULL AND renewal_state = 'ended')),
            CHECK (ended_at IS NOT NULL OR renewal_state <> 'ended')
        )
        """,
        """
        CREATE TABLE {schema}.sign_in_group_roles (
            application text COLLATE "C" NOT NULL,
            issuer text COLLATE "C" NOT NULL,
            group_id text COLLATE "C" NOT NULL,
            role text COLLATE "C" NOT NULL,
            PRIMARY KEY (application, issuer, group_id, role),
            FOREIGN KEY (application, issuer) REFERENCES {schema}.sign_in_issuers
        )
        """,
        """
        CREATE TABLE {schema}.sign_in_roster (
            application text COLLATE "C" NOT NULL,
            issuer text COLLATE "C" NOT NULL,
            subject text COLLATE "C" NOT NULL,
            role text COLLATE "C" NOT NULL,
            PRIMARY KEY (application, issuer, subject, role),
            FOREIGN KEY (application, issuer) REFERENCES {schema}.sign_in_issuers
        )
        """,
        "CREATE INDEX sign_in_sessions_person ON {schema}.sign_in_sessions (application, issuer, subject, created_at) WHERE ended_at IS NULL",
        "CREATE INDEX sign_in_sessions_idle ON {schema}.sign_in_sessions (application, idle_expires_at) WHERE ended_at IS NULL",
        "CREATE INDEX sign_in_sessions_absolute ON {schema}.sign_in_sessions (application, absolute_expires_at) WHERE ended_at IS NULL",
        "CREATE INDEX sign_in_attempts_expiry ON {schema}.sign_in_attempts (application, expires_at)",
        """
        CREATE FUNCTION {schema}.sign_in_session_once() RETURNS trigger LANGUAGE plpgsql AS $body$
        BEGIN
            IF OLD.ended_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'ended session is immutable' USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.last_seen < OLD.last_seen OR NEW.generation < OLD.generation THEN
                RAISE EXCEPTION 'session state cannot move backwards' USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.last_seen <> OLD.last_seen THEN
                NEW.idle_expires_at := NEW.last_seen + (OLD.idle_expires_at - OLD.last_seen);
            END IF;
            RETURN NEW;
        END $body$
        """,
        "REVOKE ALL ON FUNCTION {schema}.sign_in_session_once() FROM PUBLIC",
        """
        CREATE TRIGGER sign_in_session_once BEFORE UPDATE ON {schema}.sign_in_sessions
        FOR EACH ROW EXECUTE FUNCTION {schema}.sign_in_session_once()
        """,
        """
        CREATE FUNCTION {schema}.sign_in_issuer_once() RETURNS trigger LANGUAGE plpgsql AS $body$
        BEGIN
            IF OLD.removed_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'removed issuer is immutable' USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $body$
        """,
        "REVOKE ALL ON FUNCTION {schema}.sign_in_issuer_once() FROM PUBLIC",
        """
        CREATE TRIGGER sign_in_issuer_once BEFORE UPDATE ON {schema}.sign_in_issuers
        FOR EACH ROW EXECUTE FUNCTION {schema}.sign_in_issuer_once()
        """,
        """
        DO $body$ BEGIN
            EXECUTE format('GRANT UPDATE (last_seen, ended_at, ended_reason, encrypted_renewal_key,
                renewal_key_version, initial_nonce_hash, generation, renewal_state, claim_owner, claim_until)
                ON {schema}.sign_in_sessions TO %I', regexp_replace(current_user, '_owner$', '_runtime'));
        END $body$
        """,
    ),
    (
        Grant("sign_in_issuers", ("SELECT", "INSERT")),
        Grant("sign_in_attempts", ("SELECT", "INSERT", "DELETE")),
        Grant("sign_in_sessions", ("SELECT", "INSERT")),
        Grant("sign_in_group_roles", ("SELECT",)),
        Grant("sign_in_roster", ("SELECT",)),
    ),
    additive=True,
)
