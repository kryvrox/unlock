import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import new_id, now
from db import init_db, execute, get_conn


def fresh_db():
    init_db(fresh=True)


def make_org(name="Acme Coffee Ltd"):
    org_id = new_id("org")
    execute("INSERT INTO organizations (id, name, created_at) VALUES (?,?,?)", (org_id, name, now()))
    return org_id


def make_user(email):
    user_id = new_id("usr")
    execute("INSERT INTO users (id, email, created_at) VALUES (?,?,?)", (user_id, email, now()))
    return user_id


def make_membership(user_id, org_id, role="OWNER"):
    execute(
        "INSERT INTO memberships (id, user_id, organization_id, role, created_at) VALUES (?,?,?,?,?)",
        (new_id("mem"), user_id, org_id, role, now()),
    )
