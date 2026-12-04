"""Teacher edits and deletes (archives) a class: class_service.update_class / archive_class."""
import os
import tempfile
import unittest

os.environ.setdefault("SKIP_EXTRA_STARTUP", "true")
os.environ.setdefault("SKIP_DB_INIT", "false")
os.environ.setdefault("ENV", "local")
# DB safety: app.config reads DATABASE_URL once at first import of `app`. Never let it be the dev DB.
if "iqbalai_local.db" in os.environ.get("DATABASE_URL", "iqbalai_local.db"):
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "class_edit_delete.db").replace("\\", "/")


class ClassEditDeleteTests(unittest.TestCase):
    TEACHER = 9101
    OTHER = 9102

    @classmethod
    def setUpClass(cls):
        from app import create_app

        cls.app = create_app()
        cls.app.config["TESTING"] = True
        with cls.app.app_context():
            from app.models.database_models import User
            from app.utils.db import get_db

            db = get_db()
            for uid in (cls.TEACHER, cls.OTHER):
                if not db.get(User, uid):
                    db.add(User(id=uid, username=f"teacher{uid}", useremail=f"t{uid}@example.test", password="x",
                                groq_api_key="", class_standard="9", medium="English", role="teacher"))
            db.commit()

    def _make_class(self, code):
        from app.models.lms_models import SchoolClass
        from app.utils.db import get_db

        db = get_db()
        c = SchoolClass(teacher_id=self.TEACHER, name="class 9th", description="old", join_code=code, grade_level="9")
        db.add(c)
        db.commit()
        db.refresh(c)
        return c

    def test_update_renames_and_trims(self):
        with self.app.app_context():
            from app.services.lms import class_service

            c = self._make_class("EDT00001")
            out = class_service.update_class(c.id, self.TEACHER, name="  Class 9 - Blue  ", description="Morning section")
            self.assertEqual(out.name, "Class 9 - Blue")
            self.assertEqual(out.description, "Morning section")

    def test_update_rejects_blank_name_and_other_teacher(self):
        with self.app.app_context():
            from app.services.lms import class_service
            from app.services.lms.exceptions import LMSValidationError

            c = self._make_class("EDT00002")
            with self.assertRaises(LMSValidationError):
                class_service.update_class(c.id, self.TEACHER, name="   ")
            with self.assertRaises(LMSValidationError):
                class_service.update_class(c.id, self.OTHER, name="Hijack")
            self.assertEqual(class_service.get_class_by_id(c.id).name, "class 9th")

    def test_delete_archives_and_hides_class(self):
        with self.app.app_context():
            from app.services.lms import class_service
            from app.services.lms.exceptions import LMSNotFoundError, LMSValidationError

            c = self._make_class("EDT00003")
            with self.assertRaises(LMSValidationError):
                class_service.archive_class(c.id, self.OTHER)
            class_service.archive_class(c.id, self.TEACHER)
            ids = [x.id for x in class_service.list_teacher_classes(self.TEACHER)]
            self.assertNotIn(c.id, ids)
            # The row (and everything hanging off it) is kept, only hidden.
            self.assertFalse(class_service.get_class_by_id(c.id).is_active)
            self.assertFalse(class_service.teacher_owns_class(self.TEACHER, c.id))
            with self.assertRaises((LMSNotFoundError, LMSValidationError)):
                class_service.enroll_student("EDT00003", 9103)


if __name__ == "__main__":
    unittest.main()
