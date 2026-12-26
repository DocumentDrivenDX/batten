\echo Use "CREATE EXTENSION databricks_auth" to load this file. \quit

CREATE FUNCTION databricks_create_role(role_name text, identity_type text)
RETURNS text
LANGUAGE plpgsql
AS $$
BEGIN
    IF upper(identity_type) NOT IN ('USER', 'SERVICE_PRINCIPAL', 'GROUP') THEN
        RAISE EXCEPTION 'unsupported identity type: %', identity_type;
    END IF;
    EXECUTE format('CREATE ROLE %I LOGIN', role_name);
    RETURN 'Role created successfully.';
END
$$;
