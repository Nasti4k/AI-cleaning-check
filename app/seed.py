"""Идемпотентный демо-сид: workspace «Чистота», роли, объекты, шаблоны, проверка и задачи."""

import secrets
from datetime import UTC, datetime, timedelta
from io import BytesIO

from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.enums import (
    AiCheck,
    InspectionStatus,
    PhotoKind,
    TaskStatus,
    TemplateStatus,
    UserRole,
)
from app.models import (
    Inspection,
    InspectionItem,
    Photo,
    Point,
    Task,
    Template,
    TemplateItem,
    User,
    Workspace,
)
from app.security import hash_password
from app.services.ocr_parsers import MSK
from app.services.scoring import calculate_score
from app.services.storage import save_image

DEMO_PASSWORD = "demo12345"
DEMO_USERS = (
    ("owner@demo.local", "Ольга", UserRole.OWNER),
    ("worker@demo.local", "Мария", UserRole.WORKER),
)

DEMO_POINTS = (
    ("БЦ «Север», офис 401", "ул. Северная, 1", "БЦ «Север»"),
    ("ТЦ «Галерея», 2 этаж", "пр. Центральный, 15", "ТЦ «Галерея»"),
    ("Офис «Вектор»", "ул. Офисная, 7", "ООО «Вектор»"),
)

# (zone, text, points, required_photo, ai_check) — обычные пункты в сумме 100.
DEMO_TEMPLATE_ITEMS = (
    ("Журнал", "Журнал уборки", 1, False, AiCheck.JOURNAL),
    ("Входная группа", "Коврики и напольное покрытие чистые, без грязи и песка",
     10, False, AiCheck.NONE),
    ("Входная группа", "Стеклянные двери и ручки без отпечатков и разводов",
     8, False, AiCheck.NONE),
    ("Лестницы", "Ступени и площадки вымыты, без мусора", 10, False, AiCheck.NONE),
    ("Лестницы", "Перила и поручни чистые, без пыли", 10, False, AiCheck.NONE),
    ("Санузлы", "Унитазы и раковины чистые, без налёта и запаха",
     10, False, AiCheck.NONE),
    ("Санузлы", "Зеркала и смесители без разводов", 10, False, AiCheck.NONE),
    ("Санузлы", "Расходники (мыло, бумага, полотенца) восполнены",
     8, False, AiCheck.NONE),
    ("Кухня", "Столешницы и раковины чистые, без крошек и жира",
     10, False, AiCheck.NONE),
    ("Кухня", "Бытовая техника (микроволновка, холодильник) чистая",
     12, False, AiCheck.NONE),
    ("Кабинеты и коридоры", "Полы вымыты, плинтусы и углы без пыли",
     8, False, AiCheck.NONE),
    ("Кабинеты и коридоры", "Мусорные корзины пусты, пакеты заменены",
     4, False, AiCheck.NONE),
)

DEMO_DRAFT_ITEMS = (
    ("Входная группа", "Вход и витрины чистые", 5, False, AiCheck.NONE),
    ("Санузлы", "Санузлы чистые, расходники есть", 5, False, AiCheck.NONE),
)


def _demo_image(color: str, accent: str) -> bytes:
    """Простая картинка-заглушка для демо-фото (без текста и персональных данных)."""
    image = Image.new("RGB", (800, 600), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 760, 560), outline=accent, width=6)
    draw.line((80, 480, 720, 480), fill=accent, width=10)
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _seed_demo_tree(db: Session, workspace: Workspace, owner: User, worker: User) -> bool:
    created = False
    points: dict[str, Point] = {}
    for name, address, client_name in DEMO_POINTS:
        point = db.scalar(
            select(Point).where(Point.workspace_id == workspace.id, Point.name == name)
        )
        if point is None:
            point = Point(
                workspace_id=workspace.id,
                name=name,
                address=address,
                client_name=client_name,
            )
            db.add(point)
            db.flush()
            created = True
        points[name] = point

    template = db.scalar(
        select(Template).where(
            Template.workspace_id == workspace.id,
            Template.title == "Ежедневная уборка БЦ",
        )
    )
    if template is None:
        template = Template(
            workspace_id=workspace.id,
            title="Ежедневная уборка БЦ",
            description=(
                "Ежедневный чек-лист для бизнес-центра: входная группа, лестницы, "
                "санузлы, кухня, кабинеты и журнал уборки."
            ),
            status=TemplateStatus.PUBLISHED,
            created_by=owner.id,
        )
        db.add(template)
        db.flush()
        for index, (zone, text, points_count, photo, ai_check) in enumerate(
            DEMO_TEMPLATE_ITEMS
        ):
            db.add(
                TemplateItem(
                    template_id=template.id,
                    zone=zone,
                    text=text,
                    points=points_count,
                    required_photo=photo,
                    critical=False,
                    ai_check=ai_check,
                    order_index=index,
                )
            )
        db.flush()
        created = True

    draft = db.scalar(
        select(Template).where(
            Template.workspace_id == workspace.id,
            Template.title == "Уборка ТЦ, 2 этаж (черновик)",
        )
    )
    if draft is None:
        draft = Template(
            workspace_id=workspace.id,
            title="Уборка ТЦ, 2 этаж (черновик)",
            description="Черновик шаблона для торгового центра.",
            status=TemplateStatus.DRAFT,
            created_by=owner.id,
        )
        db.add(draft)
        db.flush()
        for index, (zone, text, points_count, photo, ai_check) in enumerate(
            DEMO_DRAFT_ITEMS
        ):
            db.add(
                TemplateItem(
                    template_id=draft.id,
                    zone=zone,
                    text=text,
                    points=points_count,
                    required_photo=photo,
                    critical=False,
                    ai_check=ai_check,
                    order_index=index,
                )
            )
        db.flush()
        created = True

    existing_submitted = db.scalar(
        select(Inspection).where(
            Inspection.workspace_id == workspace.id,
            Inspection.status == InspectionStatus.SUBMITTED,
        )
    )
    if existing_submitted is None:
        now = datetime.now(UTC)
        completed_at = now - timedelta(days=2)
        point = points["БЦ «Север», офис 401"]
        inspection = Inspection(
            workspace_id=workspace.id,
            point_id=point.id,
            template_id=template.id,
            inspector_id=owner.id,
            assignee_id=worker.id,
            status=InspectionStatus.SUBMITTED,
            comment="Демо-проверка за прошлую дату",
            public_token=secrets.token_urlsafe(16),
            inspection_date=completed_at.astimezone(MSK).date(),
            period_days=7,
            completed_at=completed_at,
        )
        db.add(inspection)
        db.flush()

        inspection_items: list[InspectionItem] = []
        for index, item in enumerate(template.items):
            if item.ai_check == AiCheck.JOURNAL:
                answer_bool = None
                passed = None
                comment = None
            else:
                failed = (
                    "Бытовая техника" in item.text
                    or "Расходники" in item.text
                )
                answer_bool = not failed
                passed = not failed
                comment = (
                    "На полке микроволновки жирные пятна"
                    if "Бытовая техника" in item.text
                    else (
                        "Не пополнены расходники (бумага, мыло)"
                        if "Расходники" in item.text
                        else None
                    )
                )
            inspection_item = InspectionItem(
                inspection_id=inspection.id,
                template_item_id=item.id,
                zone=item.zone,
                text=item.text,
                points=item.points,
                required_photo=item.required_photo,
                critical=False,
                ai_check=item.ai_check,
                answer_bool=answer_bool,
                comment=comment,
                passed=passed,
                order_index=index,
            )
            db.add(inspection_item)
            inspection_items.append(inspection_item)
        db.flush()

        score = calculate_score(inspection_items)
        inspection.earned_points = score.earned_points
        inspection.max_points = score.max_points
        inspection.score_percent = score.score_percent
        inspection.critical_failed = False
        inspection.passed = score.passed

        failed_items = [
            item
            for item in inspection_items
            if item.ai_check != AiCheck.JOURNAL and not item.passed
        ]
        for failed_item in failed_items:
            is_closed_demo = "Расходники" in failed_item.text
            task = Task(
                workspace_id=workspace.id,
                inspection_id=inspection.id,
                inspection_item_id=failed_item.id,
                point_id=point.id,
                title=f"Устранить: {failed_item.text}"[:300],
                description=(
                    f"Зона: {failed_item.zone}\nОбъект: {point.name}\n"
                    f"Комментарий: {failed_item.comment or '—'}"
                ),
                assignee_id=worker.id,
                due_at=(
                    completed_at + timedelta(hours=24)
                    if is_closed_demo
                    else now - timedelta(hours=5)
                ),
                status=TaskStatus.CLOSED if is_closed_demo else TaskStatus.OPEN,
            )
            db.add(task)
            db.flush()
            if is_closed_demo:
                evidence_saved = save_image(
                    _demo_image("#dbe7ee", "#8aa4b5"), workspace.id
                )
                evidence = Photo(
                    workspace_id=workspace.id,
                    inspection_item_id=failed_item.id,
                    kind=PhotoKind.EVIDENCE,
                    storage_key=evidence_saved.storage_key,
                    thumb_key=evidence_saved.thumb_key,
                    mime=evidence_saved.mime,
                    size=evidence_saved.size,
                    width=evidence_saved.width,
                    height=evidence_saved.height,
                )
                db.add(evidence)
                db.flush()
                task.before_photo_id = evidence.id
                after_saved = save_image(
                    _demo_image("#e4f2e8", "#4f9a6a"), workspace.id
                )
                after = Photo(
                    workspace_id=workspace.id,
                    task_id=task.id,
                    kind=PhotoKind.AFTER,
                    storage_key=after_saved.storage_key,
                    thumb_key=after_saved.thumb_key,
                    mime=after_saved.mime,
                    size=after_saved.size,
                    width=after_saved.width,
                    height=after_saved.height,
                )
                db.add(after)
                db.flush()
                task.after_photo_id = after.id
                task.closed_at = completed_at + timedelta(hours=22)
                task.closed_by = worker.id
                task.started_at = completed_at + timedelta(hours=3)
                task.close_comment = "Расходники пополнены, фото приложено."
        created = True

    # Демо-пункт «Унитазы…» — обычный пункт с ответом Да/Нет, фото необязательно.
    sanitary_template_items = db.scalars(
        select(TemplateItem)
        .join(Template, Template.id == TemplateItem.template_id)
        .where(
            Template.workspace_id == workspace.id,
            TemplateItem.text.like("Унитазы и раковины%"),
        )
    ).all()
    for item in sanitary_template_items:
        if item.required_photo:
            item.required_photo = False
            created = True

    draft_sanitary_items = db.scalars(
        select(InspectionItem)
        .join(Inspection, Inspection.id == InspectionItem.inspection_id)
        .where(
            Inspection.workspace_id == workspace.id,
            Inspection.status == InspectionStatus.DRAFT,
            InspectionItem.text.like("Унитазы и раковины%"),
        )
    ).all()
    for item in draft_sanitary_items:
        if item.required_photo and item.ai_check == AiCheck.NONE:
            item.required_photo = False
            created = True

    journal_template_items = db.scalars(
        select(TemplateItem)
        .join(Template, Template.id == TemplateItem.template_id)
        .where(
            Template.workspace_id == workspace.id,
            TemplateItem.ai_check == AiCheck.JOURNAL,
        )
    ).all()
    for item in journal_template_items:
        if item.required_photo:
            item.required_photo = False
            created = True

    return created


def seed_demo(db: Session) -> bool:
    """Создаёт демо-данные, если их ещё нет. True — если что-то добавил."""
    workspace = db.scalar(
        select(Workspace).join(User, User.workspace_id == Workspace.id).where(
            User.email == DEMO_USERS[0][0]
        )
    )
    created = False
    if workspace is None:
        workspace = db.scalar(select(Workspace).where(Workspace.name == "Чистота"))
    if workspace is None:
        workspace = Workspace(name="Чистота")
        db.add(workspace)
        db.flush()
        created = True

    users_by_email = {
        user.email: user
        for user in db.scalars(select(User).where(User.workspace_id == workspace.id))
    }
    if any(email not in users_by_email for email, _, _ in DEMO_USERS):
        password_hash = hash_password(DEMO_PASSWORD)
        for email, name, role in DEMO_USERS:
            if email in users_by_email:
                continue
            user = User(
                workspace_id=workspace.id,
                email=email,
                password_hash=password_hash,
                name=name,
                role=role,
                is_active=True,
            )
            db.add(user)
            db.flush()
            users_by_email[email] = user
        created = True

    owner = users_by_email[DEMO_USERS[0][0]]
    worker = users_by_email[DEMO_USERS[1][0]]
    if _seed_demo_tree(db, workspace, owner, worker):
        created = True

    if created:
        db.commit()
    return created


def main() -> None:
    with SessionLocal() as db:
        created = seed_demo(db)
    print("seed: демо-данные созданы" if created else "seed: демо-данные уже есть")


if __name__ == "__main__":
    main()
