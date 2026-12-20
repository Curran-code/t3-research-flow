import concurrent.futures
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import memory


def connect(path=':memory:'):
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    return db


def note(db, summary='性能尚待复核', **changes):
    fields = dict(section='整体架构', title='Baseline E001', summary=summary,
                  detail='卷积核大小 3×3，采用 seed-21，验证集 mAP 81.3%。',
                  source='E001', evidence='run42/results.json')
    fields.update(changes)
    return memory.write(db, **fields)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        memory.schema(self.db)
        self.db.commit()

    def test_fts_literal_terms_multiple_languages_no_detail_leak(self):
        mem = note(self.db)
        note(self.db, 'validation', source='E002', title='E002', detail='only validation', evidence='')
        for q in ['卷积核', 'E001 mAp', '卷积、SEED-21', 'baseline 81.3%', '复 3×3',
                  '架构，性', 'run42/results.json']:
            result = memory.search(self.db, query=q)
            self.assertEqual([x['id'] for x in result['items']], [mem['id']], q)
            self.assertNotIn('detail', result['items'][0])
        for query in ['卷积 E002', 'missing" OR "baseline', 'x"y', '%_', 'MATCH *', '"]']:
            self.assertEqual(memory.search(self.db, query)['items'], [], query)
        self.assertEqual(memory.search(self.db, '架构', sections=['失败记录'])['items'], [])
        self.assertEqual(len(memory.search(self.db, sections=['整体架构', '其他'])['items']), 2)

    def test_slow_path_when_trigram_is_unavailable(self):
        note(self.db, '数据增强')
        with patch.object(memory, '_has_index', return_value=False):
            self.assertEqual(len(memory.search(self.db, '增强 Seed-21')['items']), 1)
            self.assertEqual(memory.search(self.db, '缺失增强')['items'], [])

    def test_versions_and_retired_terms(self):
        first = note(self.db, '过期结论', key='status')
        repeat = note(self.db, '过期结论', key='status')
        self.assertFalse(repeat['inserted'])
        self.assertEqual(first['id'], repeat['id'])
        latest = note(self.db, '新进展', section='当前进展', key='status')
        self.assertEqual(latest['version'], 2)
        self.assertEqual(memory.search(self.db, '过期结论')['items'], [])
        self.assertEqual(memory.search(self.db, sections=['整体架构'])['items'], [])
        old = memory.search(self.db, '过期结论', history=True)['items']
        self.assertEqual([item['id'] for item in old], [first['id']])
        self.assertEqual(memory.get(self.db, first['id'])['summary'], '过期结论')
        self.assertEqual(note(self.db, '过期结论', key='status')['version'], 3)
        self.assertTrue(note(self.db)['inserted'])
        self.assertFalse(note(self.db)['inserted'])

    def test_detail_character_pagination(self):
        detail = '首行\n数值 α=1e-6，位置 📂'
        ident = note(self.db, detail=detail)['id']
        offset, collected = 0, ''
        while offset is not None:
            part = memory.get(self.db, ident, offset=offset, limit=3)
            self.assertEqual(part['total'], len(detail))
            self.assertEqual(part['offset'], offset)
            collected += part['detail']
            offset = part['next_offset']
        self.assertEqual(detail, collected)
        self.assertEqual(memory.get(self.db, ident, len(detail) + 1)['detail'], '')
        with self.assertRaises(ValueError):
            memory.get(self.db, -1)

    def test_overview_and_character_budget(self):
        note(self.db, '研究方向说明', section='研究目标')
        for i in range(9):
            note(self.db, f'记录{i}', section='实验记录')
        result = memory.search(self.db, limit=2)
        self.assertTrue(result['truncated'])
        self.assertEqual({x['section'] for x in result['items']}, {'研究目标', '实验记录'})
        note(self.db, '包含换行\n和引号"的中文' * 900, evidence='\\file\n' * 200)
        for budget in [33, 59, 204, 260, 400, 801, 2600, 8300]:
            out = memory.search(self.db, budget=budget)
            self.assertLessEqual(len(json.dumps(out, ensure_ascii=False)), budget)
            self.assertTrue(out['truncated'])
            if budget >= 260:
                self.assertGreater(len(out['items']), 0)
        note(self.db, '架构背景' * 1200, section='整体架构')
        out = memory.search(self.db)
        self.assertEqual({x['section'] for x in out['items']}, {'研究目标', '整体架构', '实验记录'})

    def test_schema_and_index_obey_transaction(self):
        self.db.execute("BEGIN")
        memory.schema(self.db)
        note(self.db)
        self.db.rollback()
        self.assertEqual(memory.search(self.db, 'seed')['items'], [])
        self.assertEqual(memory.search(self.db)['items'], [])
        other = connect()
        self.addCleanup(other.close)
        other.execute("BEGIN")
        memory.schema(other)
        other.rollback()
        self.assertIsNone(other.execute("SELECT 1 FROM sqlite_master WHERE name='rf_notes'").fetchone())

    def test_concurrent_writers_same_key(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
            path = Path(folder) / 'synthetic.db'
            owner = connect(path)
            try:
                memory.schema(owner)
                owner.commit()

                def submit(summary):
                    writer = connect(path)
                    try:
                        with writer:
                            return note(writer, summary=summary, key='same')
                    finally:
                        writer.close()

                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    duplicate = list(pool.map(submit, ['duplicate'] * 16))
                    updates = list(pool.map(submit, [f'update {i}' for i in range(12)]))
                self.assertEqual(sum(x['inserted'] for x in duplicate), 1)
                self.assertEqual(sorted(x['version'] for x in updates), list(range(2, 14)))
                self.assertEqual(len(memory.search(owner, 'update')['items']), 1)
            finally:
                owner.close()


if __name__ == '__main__':
    unittest.main()
