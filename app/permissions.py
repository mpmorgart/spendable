"""Permission catalogue and built-in roles."""

FINANCE_READ = "finance.read"
FINANCE_WRITE = "finance.write"
FINANCE_SHARE = "finance.share"
USERS_READ = "users.read"
USERS_CREATE = "users.create"
USERS_UPDATE = "users.update"
USERS_DISABLE = "users.disable"
USERS_DELETE = "users.delete"
USERS_RESET = "users.reset_credentials"
USERS_ASSIGN_ROLE = "users.assign_role"
ROLES_MANAGE = "roles.manage"
AUDIT_READ = "audit.read"
SYSTEM_MANAGE = "system.manage"

ALL_PERMISSIONS: dict[str, str] = {
    FINANCE_READ: "View own finances (paychecks, bills, debts, budget)",
    FINANCE_WRITE: "Create, edit and delete own financial records",
    FINANCE_SHARE: "Share own finances with other users",
    USERS_READ: "View the user list",
    USERS_CREATE: "Create users",
    USERS_UPDATE: "Edit user names and emails",
    USERS_DISABLE: "Enable or disable users and end their sessions",
    USERS_DELETE: "Delete users and all of their data",
    USERS_RESET: "Reset passwords and two-factor authentication",
    USERS_ASSIGN_ROLE: "Change a user's role",
    ROLES_MANAGE: "Create, edit and delete roles",
    AUDIT_READ: "View the audit log",
    SYSTEM_MANAGE: "System settings and test emails",
}

ADMIN_ROLE = "Administrator"

BUILTIN_ROLES: dict[str, tuple[str, set[str]]] = {
    ADMIN_ROLE: ("Full access to everything", set(ALL_PERMISSIONS)),
    "User Manager": (
        "Manages user accounts but cannot change roles or system settings",
        {
            FINANCE_READ, FINANCE_WRITE, FINANCE_SHARE, USERS_READ, USERS_CREATE,
            USERS_UPDATE, USERS_DISABLE, USERS_RESET, AUDIT_READ,
        },
    ),
    "Member": ("Manages their own finances", {FINANCE_READ, FINANCE_WRITE, FINANCE_SHARE}),
    "Read Only": ("Can only view their own finances", {FINANCE_READ}),
}

DEFAULT_ROLE = "Member"
