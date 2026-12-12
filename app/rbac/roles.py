"""
Role definitions for RBAC system
"""
from enum import Enum


class Role(str, Enum):
    """User roles in the system"""
    STUDENT = "student"
    TEACHER = "teacher"
    # "admin" is the Super Admin: the original full-access role. The stored
    # value stays "admin" so existing accounts, sessions and checks keep working.
    ADMIN = "admin"
    # Limited admin, shown in the UI as "Admin": only SUB_ADMIN_SECTIONS.
    SUB_ADMIN = "sub_admin"

    def __str__(self):
        return self.value
    
    @classmethod
    def from_string(cls, role_str: str) -> 'Role':
        """Convert string to Role enum"""
        role_str = role_str.lower().strip()
        for role in cls:
            if role.value == role_str:
                return role
        # Default to student if invalid role
        return cls.STUDENT
    
    @classmethod
    def is_valid(cls, role_str: str) -> bool:
        """Check if a string is a valid role"""
        role_str = role_str.lower().strip()
        return role_str in [role.value for role in cls]
    
    @classmethod
    def get_all(cls) -> list[str]:
        """Get all role values as strings"""
        return [role.value for role in cls]


# Display names: the stored "admin" role is the Super Admin.
ROLE_LABELS = {
    Role.STUDENT.value: "Student",
    Role.TEACHER.value: "Teacher",
    Role.ADMIN.value: "Super Admin",
    Role.SUB_ADMIN.value: "Admin",
}

# Roles that can open the Admin Console (/admin/).
ADMIN_PANEL_ROLES = (Role.ADMIN.value, Role.SUB_ADMIN.value)

# Admin Console sections the limited "Admin" (sub_admin) role may open.
# The Super Admin ("admin") can open every section.
SUB_ADMIN_SECTIONS = frozenset({"diagnostic", "student-reports", "daily-usage", "analytics"})


def admin_sections_for_role(role_str) -> frozenset | None:
    """Sections a role may open in the Admin Console.

    None means every section (Super Admin); an empty set means no access.
    """
    role = (role_str or "").strip().lower()
    if role == Role.ADMIN.value:
        return None
    if role == Role.SUB_ADMIN.value:
        return SUB_ADMIN_SECTIONS
    return frozenset()
