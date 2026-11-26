"""Interactive, local-only account provisioning. No web registration endpoint."""
import argparse
import getpass
import warnings

try:
    from .auth import AuthError, Store
except ImportError:
    from auth import AuthError, Store


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create or recover the single local CodePulse AI owner. Passwords are never command-line arguments.")
    parser.add_argument("action", choices=["create-owner", "reset-password"])
    parser.add_argument("--database", help="Optional absolute authentication database path (never the history database).")
    args = parser.parse_args(argv)
    try:
        store = Store(args.database)
        exists = store.configured()
        if args.action == "create-owner" and exists:
            raise AuthError(409, "An owner already exists. Nothing changed; use reset-password for recovery.")
        if args.action == "reset-password" and not exists:
            raise AuthError(400, "No owner exists. Use create-owner first.")
        print("Authentication database:", store.path)
        username = input("Owner username: ").strip()
        email = input("Optional email (press Enter to skip): ").strip() if args.action == "create-owner" else None
        if args.action == "reset-password" and input("Type RESET to change the password and invalidate all sessions: ") != "RESET":
            print("Cancelled; nothing changed.")
            return 1
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Password (12-1024 characters): ")
            confirmation = getpass.getpass("Confirm password: ")
        if password != confirmation:
            raise AuthError(400, "Passwords do not match; nothing changed.")
        if args.action == "create-owner":
            store.create_owner(username, email, password)
        else:
            store.reset_password(username, password)
        print("Owner account created." if args.action == "create-owner" else "Password changed; all sessions invalidated.")
        return 0
    except (AuthError, EOFError, KeyboardInterrupt, getpass.GetPassWarning) as exc:
        print(str(exc) if isinstance(exc, AuthError) else "Setup cancelled. Run this command in an interactive PowerShell terminal with hidden password input.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
