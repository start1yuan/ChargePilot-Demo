"""Create missing local-only secrets without overwriting user configuration."""

import secrets

from dotenv import dotenv_values

from backend.app.core.settings import ROOT


def main():
    path = ROOT / ".env"
    if not path.exists():
        path.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    values = dotenv_values(path, encoding="utf-8-sig")
    additions = []
    for key in ("POSTGRES_PASSWORD", "JWT_SECRET"):
        if not values.get(key):
            additions.append(f"{key}={secrets.token_urlsafe(32)}")
    if additions:
        with path.open("a", encoding="utf-8") as out:
            out.write(
                "\n# Generated local-only secrets; never commit.\n" + "\n".join(additions) + "\n"
            )
    print("Local .env ready; existing values preserved; secrets not displayed.")


if __name__ == "__main__":
    main()
