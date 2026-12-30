"""Runs a Rio Web checkout for the tests. rio_web.py starts this with the checkout's own Python, against
a database it made for the run; nothing in the checkout is written to.

    python rio_web_server.py <checkout> <port> <folder>     (with POSTGRES_* and the secrets set)

It never loads the checkout's .env, which names the deployed database. It seeds the tables the way
`flask wipe-db` does, adds what a game needs (two players, a community, a game mode) and prints one line
of JSON with their names and keys before it serves.
"""

import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    checkout, port, folder = Path(sys.argv[1]).resolve(), int(sys.argv[2]), Path(sys.argv[3]).resolve()
    # The app's log goes in the current folder and uploads in one of its own
    os.chdir(folder)
    uploads = folder / "uploads"
    uploads.mkdir()
    host = os.environ["POSTGRES_URL"].split(":")[0]
    if host != "127.0.0.1" or os.environ.get("RIO_ENV") == "production":
        sys.exit("only for a database on this machine")

    sys.path[0] = str(checkout)
    from app import init_app, sched
    app = init_app()
    if app.config["SQLALCHEMY_DATABASE_URI"].split("@")[1].split(":")[0] != "127.0.0.1":
        sys.exit("only for a database on this machine")
    app.config["GAMES_UPLOAD_FOLDER"] = uploads
    sched.shutdown(wait=False)      # uploads are processed when the test asks, not on the minute

    from app.models import (ApiKey, Community, CommunityUser, GeckoCodeTag, RioUser, Tag, TagSet, UserGroup,
                            UserGroupUser, db)
    from app.views import db_setup
    with app.app_context():
        db_setup._seed()

        def user(name):
            u = RioUser(name, f"{name.lower().replace(' ', '')}@example.com", "bullpen")
            u.verified = True
            db.session.add(u)
            db.session.commit()
            key = ApiKey()
            key.api_key = f"api-key-of-{u.id}"
            db.session.add(key)
            db.session.commit()
            u.api_key_id = key.id
            db.session.commit()
            return u, key.api_key

        admin, admin_key = user("Bullpen Admin")
        group = UserGroup.query.filter_by(name_lowercase="admin").first()
        db.session.add(UserGroupUser(admin.id, group.id))
        comm = Community("Bullpen", admin.id, "Unofficial", False, 5, False, "For tests")
        db.session.add(comm)
        db.session.commit()
        players = [user("Bullpen"), user("Bullpen 2")]
        for u in [admin] + [p for p, _ in players]:
            db.session.add(CommunityUser(u.id, comm.id, u is admin, False, True))
        tags = [Tag(comm.id, "Bullpen", "Community", "For tests"),
                Tag(comm.id, "Bullpen mode", "Competition", "For tests")]
        for name, desc, code in json.loads(os.environ.get("BULLPEN_GECKO_CODES", "[]")):
            tag = Tag(comm.id, name, "Gecko Code", desc)
            db.session.add(tag)
            db.session.commit()
            db.session.add(GeckoCodeTag(tag.id, desc, code))
            tags.append(tag)
        now = int(time.time())
        mode = TagSet(comm.id, "Bullpen Mode", "Season", now - 86400, now + 86400 * 30)
        mode.tags = tags
        db.session.add_all(tags + [mode])
        db.session.commit()
        ready = {"admin_api_key": admin_key, "tag_set": mode.id, "tag_set_name": mode.name,
                 "players": [{"name": u.username, "rio_key": u.rio_key, "api_key": k} for u, k in players]}
    print("RIO WEB READY " + json.dumps(ready), flush=True)
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
