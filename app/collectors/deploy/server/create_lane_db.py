"""Create a database + its writer role on OUR landing-pg (idempotent), for a crawler that has its own database
(e.g. factcheck -> landing_factcheck). The password is read from an env file (DB_PASSWORD=...) and passed to psql on
stdin, never on the command line or printed. Optional: --schema-file applies a DDL file as the new role.
usage: python3 create_lane_db.py <env file with DB_USER/DB_PASSWORD/DB_NAME> [--container fc-shadow-landing-pg-1]
                                 [--schema-file schema.sql] [--hba-cidr 172.30.0.16/32]"""
import argparse
import subprocess

ap = argparse.ArgumentParser()
ap.add_argument("envfile")
ap.add_argument("--container", default="fc-shadow-landing-pg-1")
ap.add_argument("--schema-file")
ap.add_argument("--hba-cidr")
a = ap.parse_args()
env = dict(l.rstrip("\r\n").split("=", 1) for l in open(a.envfile) if "=" in l)
user, pw, db = env["DB_USER"], env["DB_PASSWORD"], env["DB_NAME"]
q = pw.replace("'", "''")


def psql(dbname, sql):
    subprocess.run(["docker", "exec", "-i", a.container, "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "landing", "-d", dbname],
                   input=sql, text=True, check=True, stdout=subprocess.DEVNULL)


exists = subprocess.run(["docker", "exec", a.container, "psql", "-U", "landing", "-d", "postgres", "-Atc",
                         f"select 1 from pg_database where datname='{db}'"], capture_output=True, text=True).stdout.strip()
if not exists:
    psql("postgres", f'CREATE DATABASE "{db}";\n')
psql(db, f"""\\set pw '{q}'
SELECT format('CREATE ROLE {user} LOGIN NOSUPERUSER PASSWORD %L', :'pw') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{user}') \\gexec
SELECT format('ALTER ROLE {user} PASSWORD %L', :'pw') \\gexec
GRANT ALL ON DATABASE "{db}" TO {user};
GRANT ALL ON SCHEMA public TO {user};
""")
if a.schema_file:
    ddl = open(a.schema_file, encoding="utf-8").read()
    psql(db, f"SET ROLE {user};\n" + ddl)
if a.hba_cidr:
    line = f"host  {db} {user} {a.hba_cidr} scram-sha-256"
    subprocess.run(["docker", "exec", a.container, "sh", "-c",
                    f'f=$(psql -U landing -d postgres -Atc "show hba_file"); grep -qF "{line}" $f || sed -i "4i {line}" $f; '
                    'psql -U landing -d postgres -Atc "select pg_reload_conf()" >/dev/null'], check=True)
print(f"ok: database {db}, role {user}" + (", schema applied" if a.schema_file else "") + (f", hba {a.hba_cidr}" if a.hba_cidr else ""))
