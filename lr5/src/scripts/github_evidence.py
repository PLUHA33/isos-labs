"""Users of the realm svitlyna that came through the GitHub identity provider.

    python scripts/github_evidence.py
Keycloak admin REST API: every user with a federated identity "github", its username,
the GitHub login, the creation time, the masked email, the required actions and the
size of the user's own gallery. No tokens are requested from GitHub or printed.
"""

import datetime

from common import psql_value
from oidc import admin


def mask(email: str | None) -> str:
    if not email or "@" not in email:
        return "-"
    name, domain = email.split("@", 1)
    host, _, tld = domain.rpartition(".")
    return f"{name[:1]}***@{host[:1]}***.{tld}"


def main() -> None:
    idp = next(i for i in admin("/identity-provider/instances") if i["alias"] == "github")
    print(f"identity provider: alias {idp['alias']}, providerId {idp['providerId']}, enabled {idp['enabled']}, "
          f"syncMode {idp['config'].get('syncMode')}, firstBrokerLoginFlowAlias {idp.get('firstBrokerLoginFlowAlias')}")
    users = admin("/users?max=500&briefRepresentation=false")
    print(f"users in realm svitlyna: {len(users)}")
    found = 0
    for user in users:
        links = [f for f in admin(f"/users/{user['id']}/federated-identity") if f["identityProvider"] == "github"]
        if not links:
            continue
        found += 1
        created = datetime.datetime.fromtimestamp(user["createdTimestamp"] / 1000, datetime.UTC)
        print(f"\nusername:          {user['username']}")
        print(f"identity provider: github (GitHub login {links[0]['userName']})")
        print(f"created:           {created:%Y-%m-%d %H:%M:%S} UTC")
        print(f"email:             {mask(user.get('email'))}, verified {user.get('emailVerified')}")
        print(f"name:              {' '.join(filter(None, [user.get('firstName'), user.get('lastName')])) or '-'}")
        print(f"enabled:           {user['enabled']}, required actions {user.get('requiredActions') or '-'}")
        albums = psql_value("gallery", f"SELECT count(*) FROM albums WHERE owner_id = '{user['id']}'")
        quota = psql_value("gallery", f"SELECT used_bytes FROM user_quota WHERE owner_id = '{user['id']}'")
        print(f"gallery (sub {user['id']}): {albums} album(s), quota row "
              f"{'used ' + quota + ' B' if quota else 'not created yet (page not opened)'}")
        sessions = admin(f"/users/{user['id']}/sessions")
        print(f"active sessions:   {len(sessions)}"
              + (f", clients {sorted({c for s in sessions for c in s.get('clients', {}).values()})}" if sessions else ""))
    print(f"\nusers linked to github: {found}")


main()
