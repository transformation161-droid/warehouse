"""Write-off statement identity and exact calculations. No IO or duplicate totals store."""
from datetime import date
from decimal import Decimal
import hashlib
import json

FINANCE = ('quantity', 'cost', 'residual', 'reimbursable', 'reimbursed')
LABELS = {'quantity': 'Списано, ед.', 'cost': 'Первоначальная стоимость, ₽',
          'residual': 'Остаточная стоимость, ₽', 'reimbursable': 'К возмещению, ₽',
          'reimbursed': 'Фактически возмещено, ₽'}
GRAPH_METRICS = ('residual', 'quantity', 'cost', 'delta')

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def statement_key(site, day, document):
    return digest([site, day, document.strip() if isinstance(document, str) else document])

def calendar_period(value):
    """Derived only; never mutate the immutable source reportPeriod."""
    try:
        day=date.fromisoformat(value) if isinstance(value,str) and len(value)==10 else None
        return f'{day.year}-Q{(day.month-1)//3+1}' if day and day.isoformat()==value else ''
    except ValueError:
        return ''

def is_writeoff(row):
    return str(row.get('decisionType') or '').strip().casefold() == 'списание'

def amount(value, field):
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise ValueError(field)
    text = str(value).strip().replace('\u00a0', '').replace(' ', '').replace(',', '.')
    if len(text) > 40:
        raise ValueError(field)
    result = Decimal(text)
    if not result.is_finite() or result < 0 or result > Decimal('1000000000000') or result.as_tuple().exponent < (-6 if field == 'quantity' else -4):
        raise ValueError(field)
    return result

def review_reasons(row):
    issues = []
    a, b = row.get('reimbursable'), row.get('reimbursed')
    if a is not None and b is not None and amount(b, 'reimbursed') > amount(a, 'reimbursable'):
        issues.append('Факт выше назначения')
    if not is_writeoff(row) and any(row.get(f) not in (None, '') for f in ('reimbursable', 'reimbursed')):
        issues.append('Самостоятельное возмещение: связь с исходной позицией требует сверки')
    return issues

def metrics(rows):
    result = {}
    for field in FINANCE:
        eligible = [r for r in rows if is_writeoff(r) or field in ('reimbursable', 'reimbursed')]
        # A standalone recovery must not be added to the same source position again
        # without an established relationship. Preserve it in the statement/review list.
        ambiguous = [r for r in eligible if not is_writeoff(r)]
        confirmed = [r for r in eligible if is_writeoff(r)]
        values = [amount(r.get(field), field) for r in confirmed]
        known = [v for v in values if v is not None]
        result[field] = {
            'value': format(sum(known, Decimal(0)), 'f') if known else None,
            'knownRows': len(known), 'missingRows': len(values)-len(known),
            'unresolvedRows': len(ambiguous),
            'complete': len(values) == len(known) and not ambiguous,
        }
    return result

def graphs(rows, year, site_scope=False):
    """Sum first, then subtract within one report year; missing never becomes zero."""
    selected = [r for r in rows if calendar_period(r.get('date')).startswith(str(year)+'-Q')]
    groups = {}
    for group, field in (('sites', 'siteName'), ('tools', 'toolType'), ('reasons', 'reason')):
        buckets = {}
        for r in selected:
            buckets.setdefault((str(r.get(field) or 'Не указано'), int(calendar_period(r.get('date'))[-1])), []).append(r)
        categories = sorted({label for label, _ in buckets})
        series = []
        for label in categories:
            quarters = {}
            for q in range(1, 5):
                part = buckets.get((label,q), [])
                # With actual source rows but no write-off decision the count is a
                # confirmed zero; no source rows remains missing.
                m = metrics(part) if part else None
                if m is not None and not any(is_writeoff(r) for r in part):
                    for key in ('quantity', 'cost', 'residual'):
                        m[key] = dict(value='0', knownRows=0, missingRows=0, unresolvedRows=0, complete=True)
                quarters[q] = m
            points = {}
            for field_name in ('residual', 'quantity', 'cost'):
                points[field_name] = [quarters[q][field_name]['value'] if quarters[q] else None for q in range(1, 5)]
            values = points['residual']
            points['delta'] = [format(Decimal(values[b])-Decimal(values[a]), 'f') if values[a] is not None and values[b] is not None else None
                               for a, b in ((0,1), (1,2), (2,3), (0,3))]
            partial={key:[bool(quarters[q] and not quarters[q][key]['complete']) for q in range(1,5)] for key in ('residual','quantity','cost')}
            partial['delta']=[points['delta'][i] is not None and (partial['residual'][a] or partial['residual'][b]) for i,(a,b) in enumerate(((0,1),(1,2),(2,3),(0,3)))]
            series.append({'label': label, **points, 'partial':partial})
        groups[group] = {'series': series, 'metrics': list(GRAPH_METRICS)}
    return {'year': year, 'quarters': [f'{year}-Q{q}' for q in range(1,5)],
            'deltaLabels': ['II − I', 'III − II', 'IV − III', 'IV − I'],
            'groups': groups}
