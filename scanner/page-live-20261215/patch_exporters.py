"""patch_exporters.py <dir>: hook page_overlay into the four exports (exact, idempotent-safe edits)."""
import sys
D = sys.argv[1]
HOOK = '''{i}# Claude 2026-12-15: apply page-check results (real flights, confirmed prices).
{i}try:
{i}    import sys as _psys
{i}    for _pd in ('/data', os.path.dirname(os.path.abspath(__file__))):
{i}        if _pd not in _psys.path:
{i}            _psys.path.insert(0, _pd)
{i}    import page_overlay
{i}    page_overlay.enrich({rows}, {src})
{i}except Exception as _pe:
{i}    print(f"[page_overlay] skipped: {{_pe!r}}")

'''
EDITS = {
    'export_all_dates_hkg_v2.py': [("with open('/data/all_dates.json', 'w') as f:\n", HOOK.format(i='', rows='output', src="'HKG'"), True)],
    'export_all_dates_szx.py': [('output = {"generated": now_iso,', HOOK.format(i='', rows='results', src="'SZX'"), True),
                                ('    for d in dates_pool[:10]:\n', '    for d in dates_pool[:30]:\n', False)],
    'export_all_dates_airline.py': [("    payload = {'results': output,", HOOK.format(i='    ', rows='output', src="meta['code']"), True),
                                    ("            'flight_no': f'{airline_code}{day:02d}',  # placeholder\n",
                                     "            'flight_no': '',  # filled by page_overlay; never invent one\n", False)],
}
for f, edits in EDITS.items():
    p = f'{D}/{f}'
    try:
        s = open(p, encoding='utf-8').read()
    except FileNotFoundError:
        if D == '/data':
            raise
        print('not present, skipped:', p); continue
    assert 'page_overlay' not in s, f'{p} already patched'
    for old, new, before in edits:
        assert s.count(old) == 1, (p, old, s.count(old))
        s = s.replace(old, new + old if before else new)
    compile(s, p, 'exec')
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(s)
    print('patched', p)
