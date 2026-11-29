import unittest
from datetime import date, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    Base,
    ReimbursementRecord,
    ReimbursementStatusEvent,
    SyncRun,
)
from app.services.record_queries import (
    get_filtered_records,
    get_records_from_status_step,
    get_records_missing_number,
    search_by_amount,
)
from app.services.notion_sync import apply_record_data, normalize_notion_page
from app.services.stale_records import get_stale_records
from app.services.dashboard import get_dashboard_summary, get_reimbursed_history


def _settings():
    return SimpleNamespace(
        number_property_name="发票",
        business_number_property_name="业务编号",
        name_property_name="名称",
        status_property_name="状态",
        amount_property_name="金额",
        applicant_property_name="申请人",
        reimburse_to_property_name="报销给谁",
        remark_property_name="备注",
        files_property_name="文件和媒体",
    )


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


class BackendServiceTests(unittest.TestCase):
    def test_normalize_notion_page_handles_status_and_empty_fields(self):
        page = {
            "id": "page-1",
            "url": "https://notion.so/page-1",
            "created_time": "2026-07-01T00:00:00.000Z",
            "last_edited_time": "2026-07-02T00:00:00.000Z",
            "properties": {
                "发票": {"type": "rich_text", "rich_text": [{"plain_text": "A001"}]},
                "业务编号": {"type": "rich_text", "rich_text": [{"plain_text": "YB2026092400285"}]},
                "名称": {"type": "title", "title": [{"plain_text": "试剂"}]},
                "状态": {"type": "status", "status": {"name": "已提交"}},
                "金额": {"type": "number", "number": 182},
                "申请人": {"type": "people", "people": [{"name": "Alice"}]},
                "报销给谁": {"type": "people", "people": [{"name": "Bob"}]},
                "备注": {"type": "rich_text", "rich_text": []},
                "文件和媒体": {
                    "type": "files",
                    "files": [
                        {
                            "name": "invoice.pdf",
                            "type": "external",
                            "external": {"url": "https://example.com/invoice.pdf"},
                        }
                    ],
                },
            },
        }

        data = normalize_notion_page(page, _settings())

        self.assertEqual(data.notion_page_id, "page-1")
        self.assertEqual(data.business_number, "YB2026092400285")
        self.assertEqual(data.status, "已提交")
        self.assertEqual(data.amount, 182.0)
        self.assertEqual(data.applicant, "Alice")
        self.assertEqual(len(data.attachments), 1)
        self.assertTrue(data.content_hash)

    def test_normalize_notion_page_falls_back_to_amount_prefixed_number(self):
        page = {
            "id": "page-amount",
            "properties": {
                "发票": {"type": "rich_text", "rich_text": []},
                "名称": {"type": "title", "title": []},
                "状态": {"type": "select", "select": None},
                "金额（含税）": {"type": "number", "number": 47.5},
                "申请人": {"type": "people", "people": []},
                "报销给谁": {"type": "people", "people": []},
                "备注": {"type": "rich_text", "rich_text": []},
                "文件和媒体": {"type": "files", "files": []},
            },
        }

        data = normalize_notion_page(page, _settings())

        self.assertEqual(data.amount, 47.5)

    def test_normalize_notion_page_reads_booking_column_as_business_number(self):
        page = {
            "id": "page-booking",
            "properties": {
                "发票": {"type": "rich_text", "rich_text": []},
                "预约编号": {"type": "rich_text", "rich_text": [{"plain_text": "YB2026101900420"}]},
                "名称": {"type": "title", "title": [{"plain_text": "导光条"}]},
                "状态": {"type": "select", "select": {"name": "5-mirna签字"}},
                "金额": {"type": "number", "number": 12},
                "申请人": {"type": "people", "people": []},
                "报销给谁": {"type": "people", "people": []},
                "备注": {"type": "rich_text", "rich_text": []},
                "文件和媒体": {"type": "files", "files": []},
            },
        }

        data = normalize_notion_page(page, _settings())

        self.assertEqual(data.business_number, "YB2026101900420")

    def test_apply_record_data_creates_status_event_and_version(self):
        session = _session()
        sync_run = SyncRun(id=1, mode="test", status="running")
        session.add(sync_run)
        session.commit()

        page = {
            "id": "page-1",
            "properties": {
                "发票": {"type": "rich_text", "rich_text": [{"plain_text": "A001"}]},
                "业务编号": {"type": "rich_text", "rich_text": [{"plain_text": "YB2026092400285"}]},
                "名称": {"type": "title", "title": [{"plain_text": "试剂"}]},
                "状态": {"type": "select", "select": {"name": "已提交"}},
                "金额": {"type": "number", "number": 100},
                "申请人": {"type": "people", "people": []},
                "报销给谁": {"type": "people", "people": []},
                "备注": {"type": "rich_text", "rich_text": []},
                "文件和媒体": {"type": "files", "files": []},
            },
        }
        data = normalize_notion_page(page, _settings())

        result = apply_record_data(
            session,
            data,
            sync_run,
            now=datetime(2026, 7, 5),
            today=datetime(2026, 7, 5).date(),
        )
        session.commit()

        self.assertEqual(result, "created")
        self.assertEqual(session.scalar(select(ReimbursementRecord)).status, "已提交")
        event = session.scalar(select(ReimbursementStatusEvent))
        self.assertIsNone(event.old_status)
        self.assertEqual(event.new_status, "已提交")

    def test_amount_search_orders_by_distance(self):
        session = _session()
        now = datetime(2026, 7, 5)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="a",
                    title="a",
                    amount=181.5,
                    content_hash="a",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="b",
                    title="b",
                    amount=182.0,
                    content_hash="b",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="c",
                    title="c",
                    amount=184.5,
                    content_hash="c",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.commit()

        results = search_by_amount(session, 182.0, tolerance=1)

        self.assertEqual([item.notion_page_id for item in results], ["b", "a"])

    def test_keyword_search_matches_title_number_and_business_number(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="by-title",
                    title="琼脂糖试剂",
                    number="26952000000000000001",
                    business_number="YB2026092400285",
                    content_hash="by-title",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="by-number",
                    title="其他",
                    number="26342000000000000002",
                    content_hash="by-number",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="by-business",
                    title="另一个",
                    business_number="YB2026092400999",
                    content_hash="by-business",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.commit()

        self.assertEqual(
            [item.notion_page_id for item in get_filtered_records(session, q="琼脂糖")],
            ["by-title"],
        )
        self.assertEqual(
            [item.notion_page_id for item in get_filtered_records(session, q="26342000000000000002")],
            ["by-number"],
        )
        self.assertEqual(
            [item.notion_page_id for item in get_filtered_records(session, q="YB2026092400999")],
            ["by-business"],
        )

    def test_filtered_records_hide_completed_reimbursements(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="open6",
                    title="进行中",
                    status="6-到学校流程（已接单）",
                    amount=10,
                    content_hash="open6",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="paid7",
                    title="已到7",
                    status="7-报销到账中（已制单）",
                    amount=20,
                    content_hash="paid7",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="down8",
                    title="已down",
                    status="8-down",
                    amount=30,
                    content_hash="down8",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="done",
                    title="done",
                    status="done",
                    amount=40,
                    content_hash="done",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="unnumbered",
                    title="无数字前缀",
                    status="已提交",
                    amount=50,
                    content_hash="unnumbered",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.commit()

        results = get_filtered_records(session)
        self.assertEqual(
            [item.notion_page_id for item in results],
            ["paid7", "open6", "unnumbered"],
        )

        summary = get_dashboard_summary(session)
        self.assertEqual(summary["total_records"], 2)
        self.assertEqual(summary["total_amount"], 60.0)
        self.assertEqual(
            {row[0] for row in summary["status_rows"]},
            {"6-到学校流程（已接单）", "已提交"},
        )

    def test_invoice_number_records_start_at_status_step_two(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="step1",
                    title="刚提交",
                    status="1-发票+购买记录",
                    content_hash="step1",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step2",
                    title="入库中",
                    status="2-申请入库清单中",
                    content_hash="step2",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step7",
                    title="已制单",
                    status="7-报销到账中（已制单）",
                    content_hash="step7",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step8",
                    title="已完成",
                    status="8-down",
                    is_archived=True,
                    content_hash="step8",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="done-row",
                    title="done",
                    status="done",
                    content_hash="done-row",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.commit()

        self.assertEqual(
            [item.notion_page_id for item in get_records_from_status_step(session)],
            ["step2"],
        )

    def test_missing_number_records_include_status_seven_but_skip_filled_and_archived(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="step2-empty",
                    title="入库中空号",
                    status="2-申请入库清单中",
                    number=None,
                    content_hash="step2-empty",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step2-filled",
                    title="入库中已有号",
                    status="2-申请入库清单中",
                    number="111",
                    content_hash="step2-filled",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step7-empty",
                    title="已制单空号",
                    status="7-报销到账中（已制单）",
                    number="",
                    content_hash="step7-empty",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step7-filled",
                    title="已制单已有号",
                    status="7-报销到账中（已制单）",
                    number="222",
                    content_hash="step7-filled",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step8-archived",
                    title="已完成",
                    status="8-down",
                    number="",
                    is_archived=True,
                    content_hash="step8-archived",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="done-row",
                    title="done",
                    status="done",
                    number="",
                    content_hash="done-row",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.commit()

        self.assertEqual(
            {item.notion_page_id for item in get_records_missing_number(session)},
            {"step2-empty", "step7-empty"},
        )

    def test_stale_records_lists_idle_in_progress_items(self):
        session = _session()
        now = datetime(2026, 9, 13, 12, 0, 0)
        today = date(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="stale",
                    title="卡住的单",
                    number="A001",
                    status="5-mirna签字",
                    amount=100,
                    content_hash="stale",
                    first_synced_at=datetime(2026, 8, 1),
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="fresh",
                    title="刚推进的单",
                    number="A002",
                    status="5-mirna签字",
                    amount=80,
                    content_hash="fresh",
                    first_synced_at=datetime(2026, 8, 1),
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="early",
                    title="还在前期",
                    number="A003",
                    status="1-发票+购买记录",
                    amount=70,
                    content_hash="early",
                    first_synced_at=datetime(2026, 7, 1),
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="done",
                    title="已完成",
                    number="A004",
                    status="done",
                    amount=60,
                    content_hash="done",
                    first_synced_at=datetime(2026, 7, 1),
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="archived",
                    title="已归档",
                    number="A005",
                    status="5-mirna签字",
                    amount=40,
                    content_hash="archived",
                    first_synced_at=datetime(2026, 7, 1),
                    last_synced_at=now,
                    is_archived=True,
                ),
            ]
        )
        session.add_all(
            [
                ReimbursementStatusEvent(
                    notion_page_id="stale",
                    old_status=None,
                    new_status="5-mirna签字",
                    changed_date=date(2026, 8, 20),
                    detected_at=datetime(2026, 8, 20),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="fresh",
                    old_status=None,
                    new_status="5-mirna签字",
                    changed_date=date(2026, 9, 10),
                    detected_at=datetime(2026, 9, 10),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="early",
                    old_status=None,
                    new_status="1-发票+购买记录",
                    changed_date=date(2026, 7, 1),
                    detected_at=datetime(2026, 7, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="done",
                    old_status="3-打印出来",
                    new_status="done",
                    changed_date=date(2026, 7, 1),
                    detected_at=datetime(2026, 7, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="archived",
                    old_status=None,
                    new_status="5-mirna签字",
                    changed_date=date(2026, 7, 1),
                    detected_at=datetime(2026, 7, 1),
                ),
            ]
        )
        session.commit()

        items = get_stale_records(
            session,
            stale_days=14,
            as_of=today,
            excluded_statuses=frozenset({"done"}),
            warning_steps=frozenset({4, 5, 6, 7, 8}),
        )

        self.assertEqual([item.record.notion_page_id for item in items], ["stale"])
        self.assertEqual(items[0].stale_days, 24)
        self.assertEqual(items[0].last_progress_date, date(2026, 8, 20))

    def test_stale_records_falls_back_to_first_synced_at(self):
        session = _session()
        session.add(
            ReimbursementRecord(
                notion_page_id="no-event",
                title="没有状态事件",
                status="4-待签字",
                content_hash="no-event",
                first_synced_at=datetime(2026, 8, 1, 8, 0, 0),
                last_synced_at=datetime(2026, 9, 13, 8, 0, 0),
            )
        )
        session.commit()

        items = get_stale_records(
            session,
            stale_days=14,
            as_of=date(2026, 9, 13),
            excluded_statuses=frozenset({"done"}),
            warning_steps=frozenset({4, 5, 6, 7, 8}),
        )

        self.assertEqual([item.record.notion_page_id for item in items], ["no-event"])
        self.assertEqual(items[0].last_progress_date, date(2026, 8, 1))
        self.assertEqual(items[0].stale_days, 43)

    def test_stale_records_uses_fourteen_day_threshold(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="exactly-14",
                    title="刚好满两周",
                    status="6-到学校流程（已接单）",
                    content_hash="exactly-14",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="thirteen",
                    title="还差一天",
                    status="6-到学校流程（已接单）",
                    content_hash="thirteen",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.add_all(
            [
                ReimbursementStatusEvent(
                    notion_page_id="exactly-14",
                    old_status=None,
                    new_status="6-到学校流程（已接单）",
                    changed_date=date(2026, 8, 30),
                    detected_at=datetime(2026, 8, 30),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="thirteen",
                    old_status=None,
                    new_status="6-到学校流程（已接单）",
                    changed_date=date(2026, 8, 31),
                    detected_at=datetime(2026, 8, 31),
                ),
            ]
        )
        session.commit()

        items = get_stale_records(
            session,
            stale_days=14,
            as_of=date(2026, 9, 13),
            excluded_statuses=frozenset({"done"}),
            warning_steps=frozenset({4, 5, 6, 7, 8}),
        )

        self.assertEqual([item.record.notion_page_id for item in items], ["exactly-14"])
        self.assertEqual(items[0].stale_days, 14)

    def test_stale_records_sorts_by_status_then_idle_days(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="step7-old",
                    title="更久的步骤7",
                    status="7-报销到账中（已制单）",
                    content_hash="step7-old",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step4",
                    title="步骤4",
                    status="4-待签字",
                    content_hash="step4",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step5-newer",
                    title="较新的步骤5",
                    status="5-mirna签字",
                    content_hash="step5-newer",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="step5-older",
                    title="更久的步骤5",
                    status="5-mirna签字",
                    content_hash="step5-older",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.add_all(
            [
                ReimbursementStatusEvent(
                    notion_page_id="step7-old",
                    old_status=None,
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 7, 1),
                    detected_at=datetime(2026, 7, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="step4",
                    old_status=None,
                    new_status="4-待签字",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="step5-newer",
                    old_status=None,
                    new_status="5-mirna签字",
                    changed_date=date(2026, 8, 20),
                    detected_at=datetime(2026, 8, 20),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="step5-older",
                    old_status=None,
                    new_status="5-mirna签字",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
            ]
        )
        session.commit()

        items = get_stale_records(
            session,
            stale_days=14,
            as_of=date(2026, 9, 13),
            excluded_statuses=frozenset({"done"}),
            warning_steps=frozenset({4, 5, 6, 7, 8}),
        )

        self.assertEqual(
            [item.record.notion_page_id for item in items],
            ["step4", "step5-older", "step5-newer", "step7-old"],
        )

    def test_stale_records_includes_unarchived_step_seven_not_eight(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="open-7",
                    title="未归档的步骤7",
                    status="7-报销到账中（已制单）",
                    content_hash="open-7",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="archived-7",
                    title="已归档的步骤7",
                    status="7-报销到账中（已制单）",
                    content_hash="archived-7",
                    first_synced_at=now,
                    last_synced_at=now,
                    is_archived=True,
                ),
                ReimbursementRecord(
                    notion_page_id="step8",
                    title="步骤8",
                    status="8-down",
                    content_hash="step8",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.add_all(
            [
                ReimbursementStatusEvent(
                    notion_page_id="open-7",
                    old_status=None,
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="archived-7",
                    old_status=None,
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="step8",
                    old_status=None,
                    new_status="8-down",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
            ]
        )
        session.commit()

        items = get_stale_records(
            session,
            stale_days=14,
            as_of=date(2026, 9, 13),
            excluded_statuses=frozenset({"done"}),
            warning_steps=frozenset({4, 5, 6, 7, 8}),
        )

        self.assertEqual([item.record.notion_page_id for item in items], ["open-7"])
        self.assertEqual(items[0].status_step, 7)

    def test_reimbursed_history_counts_first_time_reaching_step_seven(self):
        session = _session()
        now = datetime(2026, 9, 13)
        session.add_all(
            [
                ReimbursementRecord(
                    notion_page_id="paid",
                    title="已报销",
                    status="7-报销到账中（已制单）",
                    amount=100,
                    content_hash="paid",
                    first_synced_at=now,
                    last_synced_at=now,
                    is_archived=True,
                ),
                ReimbursementRecord(
                    notion_page_id="paid-again",
                    title="重复进入7",
                    status="7-报销到账中（已制单）",
                    amount=50,
                    content_hash="paid-again",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
                ReimbursementRecord(
                    notion_page_id="open",
                    title="还在流程中",
                    status="6-到学校流程（已接单）",
                    amount=80,
                    content_hash="open",
                    first_synced_at=now,
                    last_synced_at=now,
                ),
            ]
        )
        session.add_all(
            [
                ReimbursementStatusEvent(
                    notion_page_id="paid",
                    old_status="6-到学校流程（已接单）",
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 8, 10),
                    detected_at=datetime(2026, 8, 10),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="paid-again",
                    old_status="6-到学校流程（已接单）",
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 8, 20),
                    detected_at=datetime(2026, 8, 20),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="paid-again",
                    old_status="5-mirna签字",
                    new_status="7-报销到账中（已制单）",
                    changed_date=date(2026, 9, 1),
                    detected_at=datetime(2026, 9, 1),
                ),
                ReimbursementStatusEvent(
                    notion_page_id="open",
                    old_status="5-mirna签字",
                    new_status="6-到学校流程（已接单）",
                    changed_date=date(2026, 8, 1),
                    detected_at=datetime(2026, 8, 1),
                ),
            ]
        )
        session.commit()

        history = get_reimbursed_history(session)

        self.assertEqual(history["count"], 2)
        self.assertEqual(history["amount"], 150.0)
        self.assertEqual(history["month_rows"], [("2026-08", 2, 150.0)])
        self.assertEqual(
            [item["record"].notion_page_id for item in history["recent"]],
            ["paid-again", "paid"],
        )

    def test_archive_import_marks_as_reimbursed_and_skips_title_amount_duplicates(self):
        from app.services.archive_sync import (
            existing_reimbursed_keys,
            mark_as_reimbursed,
            title_amount_key,
        )

        session = _session()
        now = datetime(2026, 9, 13)
        session.add(
            ReimbursementRecord(
                notion_page_id="live-paid",
                title="强力纳米胶",
                status="7-报销到账中（已制单）",
                amount=29.35,
                content_hash="live-paid",
                first_synced_at=now,
                last_synced_at=now,
            )
        )
        session.commit()

        page_ids, title_amounts = existing_reimbursed_keys(session)
        self.assertIn("live-paid", page_ids)
        self.assertIn(title_amount_key("强力纳米胶", 29.35), title_amounts)
        self.assertEqual(
            title_amount_key("强力纳米胶 (1)", 29.35),
            title_amount_key("强力纳米胶", 29.35),
        )

        data = mark_as_reimbursed(
            normalize_notion_page(
                {
                    "id": "archive-1",
                    "url": "https://notion.so/archive-1",
                    "created_time": "2025-10-31T03:23:58.000Z",
                    "last_edited_time": "2025-10-31T03:23:58.000Z",
                    "properties": {
                        "发票": {"type": "rich_text", "rich_text": []},
                        "名称": {"type": "title", "title": [{"plain_text": "强力纳米胶"}]},
                        "状态": {"type": "select", "select": {"name": "5-报销到账"}},
                        "金额": {"type": "number", "number": 29.35},
                        "申请人": {"type": "people", "people": []},
                        "报销给谁": {"type": "people", "people": []},
                        "备注": {"type": "rich_text", "rich_text": []},
                        "文件和媒体": {"type": "files", "files": []},
                    },
                },
                _settings(),
            )
        )
        self.assertEqual(data.status, "7-报销到账中（已制单）")
        self.assertEqual(data.notion_created_time, datetime(2025, 10, 31, 3, 23, 58))
        self.assertIn(title_amount_key(data.title, data.amount), title_amounts)

        from app.services.archive_sync import is_empty_archive_row

        empty = mark_as_reimbursed(
            normalize_notion_page(
                {
                    "id": "archive-empty",
                    "url": "https://notion.so/archive-empty",
                    "created_time": "2026-09-13T07:40:00.000Z",
                    "properties": {
                        "发票": {"type": "rich_text", "rich_text": []},
                        "名称": {"type": "title", "title": []},
                        "状态": {"type": "select", "select": None},
                        "金额": {"type": "number", "number": None},
                        "申请人": {"type": "people", "people": []},
                        "报销给谁": {"type": "people", "people": []},
                        "备注": {"type": "rich_text", "rich_text": []},
                        "文件和媒体": {"type": "files", "files": []},
                    },
                },
                _settings(),
            )
        )
        self.assertTrue(is_empty_archive_row(empty))

    def test_mark_as_reimbursed_keeps_status_eight(self):
        from app.services.archive_sync import mark_as_reimbursed

        data = mark_as_reimbursed(
            normalize_notion_page(
                {
                    "id": "moved-8",
                    "url": "https://notion.so/moved-8",
                    "created_time": "2026-09-30T00:00:00.000Z",
                    "last_edited_time": "2026-09-30T00:00:00.000Z",
                    "properties": {
                        "发票": {"type": "rich_text", "rich_text": []},
                        "名称": {"type": "title", "title": [{"plain_text": "钳子"}]},
                        "状态": {"type": "select", "select": {"name": "8-down"}},
                        "金额": {"type": "number", "number": 26.4},
                        "申请人": {"type": "people", "people": []},
                        "报销给谁": {"type": "people", "people": []},
                        "备注": {"type": "rich_text", "rich_text": []},
                        "文件和媒体": {"type": "files", "files": []},
                    },
                },
                _settings(),
            )
        )
        self.assertEqual(data.status, "8-down")

    def test_archive_import_keeps_stronger_local_status(self):
        from app.services.archive_sync import keep_stronger_local_status, mark_as_reimbursed

        session = _session()
        now = datetime(2026, 10, 1)
        session.add(
            ReimbursementRecord(
                notion_page_id="moved-8",
                title="钳子",
                status="8-down",
                amount=26.4,
                content_hash="local-8",
                first_synced_at=now,
                last_synced_at=now,
            )
        )
        session.commit()
        incoming = mark_as_reimbursed(
            normalize_notion_page(
                {
                    "id": "moved-8",
                    "url": "https://notion.so/moved-8",
                    "created_time": "2026-09-30T00:00:00.000Z",
                    "properties": {
                        "发票": {"type": "rich_text", "rich_text": []},
                        "名称": {"type": "title", "title": [{"plain_text": "钳子"}]},
                        "状态": {"type": "select", "select": None},
                        "金额": {"type": "number", "number": 26.4},
                        "申请人": {"type": "people", "people": []},
                        "报销给谁": {"type": "people", "people": []},
                        "备注": {"type": "rich_text", "rich_text": []},
                        "文件和媒体": {"type": "files", "files": []},
                    },
                },
                _settings(),
            )
        )
        self.assertEqual(incoming.status, "7-报销到账中（已制单）")
        kept = keep_stronger_local_status(session, incoming)
        self.assertEqual(kept.status, "8-down")
        self.assertNotEqual(kept.content_hash, incoming.content_hash)

    def test_next_version_no_counts_unflushed_rows(self):
        from app.db.models import ReimbursementRecordVersion
        from app.schemas.reimbursement import ReimbursementRecordData
        from app.services.record_domain import add_version, next_version_no

        session = _session()
        data = ReimbursementRecordData(
            notion_page_id="page-1",
            notion_url=None,
            number=None,
            title="电摩机",
            status="8-down",
            amount=179.0,
            applicant=None,
            reimbursed_to=None,
            remark=None,
            attachments=[],
            content_hash="hash-a",
            notion_created_time=None,
            notion_last_edited_time=None,
            raw_properties_json=None,
            raw_page_json=None,
        )
        session.add(
            ReimbursementRecordVersion(
                notion_page_id="page-1",
                version_no=9,
                snapshot_date=date(2026, 10, 1),
                title="电摩机",
                status="8-down",
                content_hash="hash-9",
            )
        )
        session.commit()
        self.assertEqual(next_version_no(session, "page-1"), 10)
        add_version(session, data, sync_run_id=1, today=date(2026, 10, 1))
        self.assertEqual(next_version_no(session, "page-1"), 11)

    def test_sync_all_skips_when_already_running(self):
        from app.services import archive_sync

        archive_sync._SYNC_LOCK.acquire()
        try:
            result = archive_sync.sync_all_reimbursements(mode="manual")
        finally:
            archive_sync._SYNC_LOCK.release()
        self.assertIsNone(result)

    def test_move_page_to_database_posts_move_endpoint(self):
        from unittest.mock import MagicMock, patch

        from app import notion_client as notion_client_module
        from app.notion_client import move_page_to_database

        notion_client_module._DATA_SOURCE_IDS.clear()
        dest = "2d199adbdb7b80b08325f745982b1960"
        dest_hyphen = "2d199adb-db7b-80b0-8325-f745982b1960"
        notion = MagicMock()
        notion.options.auth = "secret_test"
        notion.pages.retrieve.return_value = {
            "id": "page-8",
            "parent": {"type": "database_id", "database_id": dest_hyphen},
        }

        def fake_request(method, url, headers=None, json=None, timeout=None):
            response = MagicMock()
            response.status_code = 200
            response.content = b"{}"
            if method == "GET" and "/databases/" in url:
                response.json.return_value = {
                    "data_sources": [{"id": "11111111-1111-1111-1111-111111111111"}]
                }
                response.content = b'{"data_sources":[{"id":"11111111-1111-1111-1111-111111111111"}]}'
            elif method == "POST" and url.endswith("/move"):
                self.assertEqual(json["parent"]["type"], "data_source_id")
                response.json.return_value = {"id": "page-8"}
            else:
                self.fail(f"unexpected request {method} {url}")
            return response

        with patch("httpx.request", side_effect=fake_request) as request:
            move_page_to_database(notion, "page-8", dest)

        methods_urls = [(call.args[0], call.args[1]) for call in request.call_args_list]
        self.assertTrue(
            any(method == "POST" and url.endswith("/pages/page-8/move") for method, url in methods_urls)
        )
        self.assertFalse(any(method == "PATCH" for method, url in methods_urls))
        notion.pages.retrieve.assert_called_once_with(page_id="page-8")
        notion.request.assert_not_called()
        notion.pages.update.assert_not_called()

    def test_move_page_to_database_raises_if_parent_unchanged(self):
        from unittest.mock import MagicMock, patch

        from app import notion_client as notion_client_module
        from app.notion_client import move_page_to_database

        notion_client_module._DATA_SOURCE_IDS.clear()
        notion = MagicMock()
        notion.options.auth = "secret_test"
        notion.pages.retrieve.return_value = {
            "parent": {"type": "database_id", "database_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}
        }

        def fake_request(method, url, headers=None, json=None, timeout=None):
            response = MagicMock()
            response.status_code = 200
            response.content = b"{}"
            if method == "GET":
                response.json.return_value = {"data_sources": [{"id": "ds-1"}]}
            else:
                response.json.return_value = {}
            return response

        with patch("httpx.request", side_effect=fake_request):
            with self.assertRaisesRegex(RuntimeError, "did not change parent"):
                move_page_to_database(notion, "page-8", "2d199adbdb7b80b08325f745982b1960")

    def test_maybe_move_completed_board_moves_status_eight(self):
        from unittest.mock import MagicMock, patch

        from app.services.notion_archive import maybe_move_completed_board_record

        data = SimpleNamespace(notion_page_id="page-8", status="8-down", title="钳子")
        page = {"parent": {"database_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
        with patch("app.notion_client.move_page_to_database") as move:
            moved = maybe_move_completed_board_record(
                data,
                page,
                notion=MagicMock(),
                archive_database_id="2d199adbdb7b80b08325f745982b1960",
            )
        self.assertTrue(moved)
        move.assert_called_once()

    def test_maybe_move_completed_board_skips_status_seven(self):
        from unittest.mock import MagicMock, patch

        from app.services.notion_archive import maybe_move_completed_board_record

        data = SimpleNamespace(notion_page_id="page-7", status="7-报销到账中（已制单）", title="已制单")
        with patch("app.notion_client.move_page_to_database") as move:
            moved = maybe_move_completed_board_record(
                data,
                {"parent": {"database_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}},
                notion=MagicMock(),
                archive_database_id="2d199adbdb7b80b08325f745982b1960",
            )
        self.assertFalse(moved)
        move.assert_not_called()

    def test_maybe_move_completed_board_skips_when_already_in_archive(self):
        from unittest.mock import MagicMock, patch

        from app.services.notion_archive import maybe_move_completed_board_record

        dest = "2d199adbdb7b80b08325f745982b1960"
        data = SimpleNamespace(notion_page_id="page-8", status="8-down", title="钳子")
        with patch("app.notion_client.move_page_to_database") as move:
            moved = maybe_move_completed_board_record(
                data,
                {"parent": {"database_id": dest}},
                notion=MagicMock(),
                archive_database_id=dest,
            )
        self.assertTrue(moved)
        move.assert_not_called()

    def test_maybe_move_completed_board_failure_does_not_raise(self):
        from unittest.mock import MagicMock, patch

        from app.services.notion_archive import maybe_move_completed_board_record

        data = SimpleNamespace(notion_page_id="page-8", status="8-down", title="钳子")
        with patch(
            "app.notion_client.move_page_to_database",
            side_effect=RuntimeError("schema mismatch"),
        ):
            moved = maybe_move_completed_board_record(
                data,
                {"parent": {"database_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}},
                notion=MagicMock(),
                archive_database_id="2d199adbdb7b80b08325f745982b1960",
            )
        self.assertFalse(moved)

    def test_sync_all_reimbursements_runs_live_then_archive(self):
        from unittest.mock import patch

        from app.services.archive_sync import sync_all_reimbursements

        order = []

        def live(**kwargs):
            order.append("live")
            return "live-run"

        def archive(**kwargs):
            order.append("archive")
            return "archive-run"

        with (
            patch(
                "app.services.archive_sync.sync_notion_reimbursements",
                side_effect=live,
            ) as live_mock,
            patch(
                "app.services.archive_sync.sync_completed_archive",
                side_effect=archive,
            ) as archive_mock,
        ):
            result = sync_all_reimbursements(mode="manual", settings="s", session_factory="sf")

        self.assertEqual(order, ["live", "archive"])
        self.assertEqual(result, ("live-run", "archive-run"))
        live_mock.assert_called_once_with(mode="manual", settings="s", session_factory="sf")
        archive_mock.assert_called_once_with(
            mode="archive-completed",
            settings="s",
            session_factory="sf",
        )

    def test_scheduled_sync_all_uses_archive_mode(self):
        from unittest.mock import patch

        from app.services.archive_sync import sync_all_reimbursements

        with (
            patch("app.services.archive_sync.sync_notion_reimbursements") as live,
            patch("app.services.archive_sync.sync_completed_archive") as archive,
        ):
            sync_all_reimbursements(mode="scheduled")

        live.assert_called_once_with(mode="scheduled", settings=None, session_factory=None)
        archive.assert_called_once_with(
            mode="scheduled-archive",
            settings=None,
            session_factory=None,
        )


if __name__ == "__main__":
    unittest.main()
