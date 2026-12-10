"""固定评测集：改错结果自动打分 + 和上一次对比。只测文字，不用麦克风，可以和 Quill 同时开着。
.venv\\Scripts\\python.exe eval_run.py [en|zh|zhzh|all]     （默认 all）
用例复用 fix_test.py 的造句（别放 history.txt 原话）；这里给每条加检查：
  must     = 结果里必须出现的写法（正则，不分大小写）
  must_not = 结果里不能出现的写法（口头禅、没删的重复、没改的错词）
没写检查的用例只记结果和耗时，下次对比时看有没有变。
每次运行存到 eval_out\\时间.json，和上一次比：通过数、耗时、哪些句子的输出变了。"""
import json, re, sys, time
from datetime import datetime
sys.stdout.reconfigure(encoding='utf-8')
import fix_test as ft

CHECKS = {
    'en': [  # 和 fix_test.CASES 一一对应
        {'must': [r'make today', r'right top|top right'], 'must_not': [r'Change Today']},
        {'must': [r'Shortcut', r'have the same distance'], 'must_not': [r'\bum\b', r'Has um']},
        {'must': [r'\bwas\b', r'ten centimeters|10 centimeters'], 'must_not': [r'\bis ten\b', r'\byes\b']},
        {'must': [r'(little|small) arrow', r'back to the top'], 'must_not': [r'\ba a\b', r'\buh\b', r'I can, I can']},
        {'must': [r'size of the button'], 'must_not': [r'\bcolor\b', r'\bno, I mean', r'the the']},
        {'must': [r'late at night', r'stressful'], 'must_not': [r'Casher', r'in night']},
        {'must': [r'makes me very tired'], 'must_not': [r'old school make me The']},
        {'must': [r'tell me how to fix this bug'], 'must_not': [r'can you, can you', r'how to, how to']},
        {'must': [r'Quill'], 'must_not': [r'Quail', r'\.\s+Is the app\.']},
        {'must': [r'click the button']},
    ],
    'zh': [{} for _ in ft.ZH_CASES],  # 说中文 → 出英文：只记结果（还没有可靠的断言）
    'zhzh': [  # 和 fix_test.ZHZH_CASES 一一对应，只给有把握的写检查
        {},
        {}, {}, {},
        {'must_not': [r'。。']},
        {'must_not': [r'okK']},
        {}, {}, {}, {}, {}, {}, {},
        {'must': [r'四点'], 'must_not': [r'三点']},
        {'must': [r'用这个.?这个是免费']},
        {'must_not': [r'那个.?那个']},
    ],
}


def cases(which):
    return {'en': ft.CASES, 'zh': ft.ZH_CASES, 'zhzh': ft.ZHZH_CASES}[which]


def grade(res, chk):
    bad = [f'缺 {p}' for p in chk.get('must', []) if not re.search(p, res, re.I)]
    bad += [f'不该有 {p}' for p in chk.get('must_not', []) if re.search(p, res, re.I)]
    return bad


def run(which):
    lang, out = ('zh', 'zh') if which == 'zhzh' else (which, 'en')
    rows, t0 = [], time.time()
    for i, (segs, chk) in enumerate(zip(cases(which), CHECKS[which], strict=True)):
        t1 = time.monotonic()
        result = ft.evaluate(segs, lang, out)
        rows.append({'i': i, 'say': ' | '.join(segs), 'out': result.text,
                     'status': result.status, 'error': result.error,
                     'sec': round(time.monotonic() - t1, 1), 'checked': bool(chk),
                     'bad': [] if result.error else grade(result.text, chk)})
    return rows, time.time() - t0


def summarize(which, rows, previous):
    old = {r['say']: r for r in previous}
    added, recovered, changed = [], [], []
    for row in rows:
        i = row['i']
        if row['error']:
            print(f'  服务回退 #{i} {row["error"]}')
            continue
        if row['bad']:
            print(f'  #{i} {", ".join(row["bad"])}\n      说：{row["say"]}\n      改：{row["out"]}')
        prior = old.get(row['say'])
        if not prior or prior.get('status') == 'fallback':
            continue
        # 用当前规则给旧输出打分，撤掉一条旧断言不算模型恢复。
        before = set(grade(prior['out'], CHECKS[which][i]))
        after = set(row['bad'])
        added.extend(f'#{i} {b}' for b in sorted(after - before))
        recovered.extend(f'#{i} {b}' for b in sorted(before - after))
        if prior['out'] != row['out']:
            changed.append(f'#{i}')
            print(f'  ~ #{i} 上次：{prior["out"]}\n      这次：{row["out"]}')
    for title, values in [('新增失败', added), ('恢复项', recovered), ('输出变化', changed)]:
        print(f'评测摘要 {which} {title}：' + ('、'.join(values) or ('无' if old else '无基线')))


def main():
    a = sys.argv[1] if len(sys.argv) > 1 else 'all'
    sets = list(CHECKS) if a == 'all' else [a]
    out = ft.HERE / 'eval_out'
    out.mkdir(exist_ok=True)
    previous = {}
    for path in reversed(sorted(out.glob('2*.json'))):
        data = json.loads(path.read_text(encoding='utf-8'))
        for w in sets:
            if w not in previous and w in data['sets']:
                previous[w] = (path.name, data['sets'][w]['rows'])
        if len(previous) == len(sets):
            break
    m = ft.get_app()
    opts = m.llm_opts
    def seeded_options():
        options, gpu = opts()
        return {**options, 'seed': 42}, gpu
    m.llm_opts = seeded_options
    report = {'model': m.LLM_MODEL, 'sets': {}}
    failures = 0
    for w in sets:
        rows, total = run(w); report['sets'][w] = {'rows': rows, 'sec': round(total, 1)}
        baseline, old = previous.get(w, ('无', []))
        statuses = [r['status'] for r in rows]
        failures += statuses.count('fallback')
        print(f'评测摘要 {w} 共 {len(rows)} 条，按设计跳过整句模型 {statuses.count("skipped")}，'
              f'模型输出 {statuses.count("model")}，服务失败/超时回退 {statuses.count("fallback")}，'
              f'措辞未命中 {sum(bool(r["bad"]) for r in rows)}，基线 {baseline}')
        summarize(w, rows, old)
    f = out / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.json')
    with f.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=1)
    print(f'评测报告 {f}（模型 {m.LLM_MODEL}）')
    return int(bool(failures))


if __name__ == '__main__':
    sys.exit(main())
