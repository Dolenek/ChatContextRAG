"""Use identical expressions for optional trigram indexes and search predicates."""


def folded(column: str) -> str:
    return f"translate(lower({column}), 'áčďéěíňóřšťúůýž', 'acdeeinorstuuyz')"


def folded_expression(mode: str) -> str:
    text = folded("c.content")
    pattern = folded("%s")
    if mode == "fuzzy":
        return f"{pattern} <%% {text}"
    # Escape LIKE metacharacters, including the escape marker itself.
    literal = f"replace(replace(replace({pattern},'!','!!'),'%%','!%%'),'_','!_')"
    return f"{text} LIKE ('%%'||{literal}||'%%') ESCAPE '!'"


def index_sql(concurrent=True):
    build = "CONCURRENTLY " if concurrent else ""
    return (f"CREATE INDEX {build}IF NOT EXISTS message_contents_fuzzy_gin "
            f"ON message_contents USING gin ({folded('content')} gin_trgm_ops)")


if __name__ == "__main__":
    import os
    import psycopg

    with psycopg.connect(os.environ["POSTGRES_DSN"], autocommit=True) as connection:
        connection.execute(index_sql())
        valid = connection.execute(
            "SELECT indisvalid FROM pg_index WHERE indexrelid="
            "to_regclass('message_contents_fuzzy_gin')"
        ).fetchone()
        if not valid or not valid[0]:
            raise RuntimeError("The trigram index is invalid. Inspect it before retrying.")
