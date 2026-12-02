#!/usr/bin/env python3
"""Figures and tables for the PARCO revision experiments, from tables/parse_revision.py's CSVs.

Usage:
  plot_revision.py <csv_dir> --fig <name> [<name> ...] [--out DIR] [--host H]
  plot_revision.py <csv_dir> --fig all
  plot_revision.py <csv_dir> --fig e9_cmax [--suicide-logs DIR] [--reuse-host H]

Figures (PNG + PDF): e1_policies, e3_cdf, e4_timeseries, e5_switch_costs, e6_heatmap,
e6_ablation, e7_mcats, e9_cmax (also e9_cmax.csv). Tables (CSV + LaTeX): e8_main_table (layout
of the paper's Table 2), e3_table. Default output directory: <csv_dir>/figures.

e9_cmax is the one figure that reuses data of another experiment, because E9cmax runs nothing
EPYC already has: it divides by the in-phase cmax 1 control, or with --suicide-logs by the
suicide times of legacy logs DIR/suicide_<threads>.stm (the paper campaign's raw data), and
marks two E6abl configurations at the top thread count (--reuse-host when E6abl rows of
several other hosts are in the CSVs).

Every other figure uses one experiment's runs only, so instrumented and uninstrumented times never
meet: E8 (uninstrumented) is the main table; E1 carries the PSCR counters
(SWITCH_STM_METRIC_PROFILE, about +3%); E7's runs all carry the throughput sampler. Means
and medians use complete runs (runs.csv ok=True) and every figure reports the failed runs it
left out. A block rejected on a CONFIG mismatch (fail_reason=config_mismatch) is not a failed run
of its label: e8_main_table lists those blocks in their own row (n_rejected in the CSV). Exit
status: 0 written; 2 a CSV the figure needs is missing or has no rows for it.
"""
import argparse
import glob
import importlib.util
import math
import os
import re
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402

FIGURES = ['e8_main_table', 'e1_policies', 'e3_cdf', 'e3_table', 'e4_timeseries', 'e5_switch_costs',
           'e6_heatmap', 'e6_ablation', 'e7_mcats', 'e9_cmax']
TABLES = {'e8_main_table', 'e3_table'}

BENCH_ORDER = ['bayes', 'genome', 'intruder', 'kmeans_low', 'kmeans_high', 'labyrinth', 'ssca2',
               'vacation_low', 'vacation_high', 'yada']
POLICY_ORDER = ['rnd', 'seq', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb']
E1_ORDER = [f'switch_{p}{s}' for p in POLICY_ORDER for s in ('', '_CI')]
E3_CDF_BENCHES = ['intruder', 'yada', 'vacation_high', 'kmeans_high']
# E9cmax: the precheck policies with one coroutine (the control: nothing to switch to) and two.
E9_CONTROL = 'switch_lafpc_CI_cmax1'
E9_SWEPT = [E9_CONTROL, 'switch_lafpc_CI_cmax2', 'switch_rndpc_CI_cmax2']
E9_REUSE_EXP = 'E6abl'                     # has these at the profile's thread count already
E9_REUSE_TAGS = ['switch_laf_CI_cmax1', 'switch_lafpc_CI']
E9_BARRIER = {'genome', 'ssca2'}           # a thread barrier disables switching (spec §4(g))

# Categorical palette (dataviz reference instance, light mode), fixed order, validated with
# validate_palette.js: adjacent CVD dE >= 11.8, normal-vision dE >= 20.5. Colour follows the
# configuration across figures. Entities that never share a chart share a slot (polka E4/E8
# vs rnd_CI E3/E6; ats E3/E4/E8 vs laf_CI cmax=1 E6).
SLOTS = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']
CONFIG_COLOR = {'suicide': SLOTS[0], 'polka': SLOTS[1], 'switch_rnd_CI': SLOTS[1],
                'shrink': SLOTS[2], 'ats': SLOTS[3], 'switch_laf_CI_cmax1': SLOTS[3],
                'mcats': SLOTS[4], 'switch_laf_CI': SLOTS[5], 'switch_lafpc_CI': SLOTS[6],
                'switch_lafb_CI': SLOTS[7]}
CONFIG_ORDER = ['suicide', 'polka', 'shrink', 'ats', 'mcats', 'switch_laf_CI_cmax1', 'switch_laf_CI',
                'switch_rnd_CI', 'switch_lafpc_CI', 'switch_lafb_CI']
MARKERS = {'suicide': 'o', 'polka': 's', 'switch_rnd_CI': 's', 'shrink': '^', 'ats': 'D',
           'switch_laf_CI_cmax1': 'D', 'mcats': 'v', 'switch_laf_CI': 'P', 'switch_lafpc_CI': 'X',
           'switch_lafb_CI': '*'}
INK, INK2, GRID, AXIS = '#191919', '#666666', '#e7e7e7', '#c2c2c2'
BLUE_RAMP = ['#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac', '#0e3d7e']
# Diverging: red (worse) - neutral gray - blue (better)
DIVERGING = LinearSegmentedColormap.from_list('rev_div', ['#b3282a', '#ec4647', '#f4a3a3', '#efefef',
                                                          '#9dc8f7', '#257de0', '#0f4a96'])
SEQUENTIAL = LinearSegmentedColormap.from_list('rev_seq', BLUE_RAMP)


class NoData(Exception):
    pass


def style():
    plt.rcParams.update({
        'font.family': 'sans-serif', 'font.size': 8, 'axes.titlesize': 8.5, 'axes.labelsize': 8,
        'xtick.labelsize': 7, 'ytick.labelsize': 7, 'legend.fontsize': 7, 'legend.frameon': False,
        'axes.edgecolor': AXIS, 'axes.labelcolor': INK, 'text.color': INK, 'xtick.color': INK2,
        'ytick.color': INK2, 'axes.spines.top': False, 'axes.spines.right': False,
        'axes.grid': True, 'grid.color': GRID, 'grid.linewidth': 0.6, 'axes.axisbelow': True,
        'lines.linewidth': 1.5, 'lines.markersize': 4, 'figure.dpi': 100, 'savefig.dpi': 200,
        'savefig.bbox': 'tight', 'pdf.fonttype': 42, 'ps.fonttype': 42})


def disp(tag):
    """The paper's label names: run labels as-is, cmax variants spelled out."""
    if '_cmax' in tag:
        base, c = tag.rsplit('_cmax', 1)
        return f'{base} (cmax={c})'
    return tag


def tex(s):
    return str(s).replace('_', r'\_')


def color(tag):
    return CONFIG_COLOR.get(tag, INK2)


def order_tags(tags):
    tags = list(dict.fromkeys(tags))
    known = [t for t in CONFIG_ORDER + E1_ORDER if t in tags]
    return list(dict.fromkeys(known + sorted(t for t in tags if t not in known)))


def order_benches(benches):
    benches = list(dict.fromkeys(benches))
    return [b for b in BENCH_ORDER if b in benches] + sorted(b for b in benches if b not in BENCH_ORDER)


def gmean(xs):
    xs = [x for x in xs if x and x > 0 and not math.isnan(x)]
    return math.exp(sum(math.log(x) for x in xs) / len(xs)) if xs else float('nan')


# ---------------------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------------------

class Data:
    def __init__(self, csv_dir, host=None, threads=None, reuse_host=None, suicide_logs=None):
        self.dir, self.host, self.threads, self._c = csv_dir, host, threads, {}
        self.reuse_host, self.suicide_logs = reuse_host, suicide_logs

    def raw(self, name):
        """The CSV without the --host and --threads filters."""
        key = ('raw', name)
        if key not in self._c:
            path = os.path.join(self.dir, f'{name}.csv')
            if not os.path.isfile(path):
                raise NoData(f'{path} not found (run tables/parse_revision.py first)')
            df = pd.read_csv(path, keep_default_na=True)
            if 'ok' in df.columns:
                df['ok'] = df['ok'].astype(str) == 'True'
            self._c[key] = df
        return self._c[key]

    def get(self, name):
        if name not in self._c:
            df = self.raw(name)
            if self.host is not None and 'host' in df.columns:
                df = df[df['host'].astype(str) == self.host]
            if self.threads is not None and 'threads' in df.columns:
                df = df[df['threads'] == self.threads]
            self._c[name] = df
        return self._c[name]

    def exp(self, name, exp):
        df = self.get(name)
        df = df[df['exp'] == exp]
        if df.empty:
            raise NoData(f'{name}.csv has no {exp} rows')
        hosts = sorted(df['host'].astype(str).unique())
        if len(hosts) > 1:
            raise NoData(f'{name}.csv has {exp} rows of several hosts {hosts}; pass --host')
        return df

    def runs(self, exp, one_thread_count=True):
        df = self.exp('runs', exp)
        counts = sorted(df['threads'].dropna().unique())
        if one_thread_count and len(counts) > 1:
            raise NoData(f'{exp} has runs at several thread counts {counts}; pass --threads')
        return df


def ok_only(runs):
    return runs[runs['ok']]


def rejected_mask(runs):
    """Blocks rev_run.py rejected on a CONFIG mismatch (rejected/ files, or a log block whose
    CONFIG: disagrees with its label). They record a build/provenance event, not a run of the
    configuration they are named after (final review I1)."""
    return runs['fail_reason'] == 'config_mismatch'


def failed_counts(runs, keys=('tag', 'bench')):
    """Runtime failures per key: ok=False, CONFIG mismatches left out (rejected_counts)."""
    return runs[~runs['ok'] & ~rejected_mask(runs)].groupby(list(keys)).size().to_dict()


def rejected_counts(runs, keys=('tag', 'bench')):
    return runs[rejected_mask(runs)].groupby(list(keys)).size().to_dict()


def save(fig, out, name):
    os.makedirs(out, exist_ok=True)
    paths = [os.path.join(out, f'{name}.{ext}') for ext in ('png', 'pdf')]
    for p in paths:
        fig.savefig(p)
    plt.close(fig)
    return paths


def note(fig, text):
    fig.text(0.0, -0.02, text, ha='left', va='top', fontsize=6.5, color=INK2, wrap=True)


# ---------------------------------------------------------------------------------------
# E8 main table (paper Table 2 layout)
# ---------------------------------------------------------------------------------------

def new_default(D):
    meta = D.get('meta')
    vals = sorted(meta[(meta['exp'] == 'E8') & (meta['key'] == 'new_default')]['value'].astype(str).unique())
    if len(vals) != 1:
        raise NoData(f'meta.csv must hold exactly one E8 new_default (from E8 meta.json), found {vals}')
    return vals[0]


def e8_main_table(D, out):
    runs = D.runs('E8')
    default = new_default(D)
    good = ok_only(runs)
    if default not in set(runs['tag']):
        raise NoData(f'E8 has no runs of new_default {default}')
    baselines = [t for t in ['ats', 'polka', 'shrink', 'suicide', 'mcats'] if t in set(runs['tag'])]
    cols = baselines + [default]
    benches = order_benches(runs['bench'].unique())
    stats = good.groupby(['bench', 'tag'])['time_s'].agg(['mean', 'std', 'count'])
    fails = failed_counts(runs)
    rejected = rejected_counts(runs)
    threads = sorted(runs['threads'].unique())
    rows = []
    for b in benches:
        dmean = stats['mean'].get((b, default), float('nan'))
        for c in cols:
            m = stats['mean'].get((b, c), float('nan'))
            rows.append({'bench': b, 'config': c, 'default': default, 'mean_s': m,
                         'std_s': stats['std'].get((b, c), float('nan')),
                         'n_ok': int(stats['count'].get((b, c), 0)), 'n_failed': int(fails.get((c, b), 0)),
                         'n_rejected': int(rejected.get((c, b), 0)),
                         'speedup': m / dmean if c != default else float('nan')})
    df = pd.DataFrame(rows)
    geo = [{'bench': 'GEOMEAN', 'config': c, 'default': default, 'mean_s': float('nan'), 'std_s': float('nan'),
            'n_ok': int(df[df.config == c]['n_ok'].sum()), 'n_failed': int(df[df.config == c]['n_failed'].sum()),
            'n_rejected': int(df[df.config == c]['n_rejected'].sum()),
            'speedup': gmean(df[df.config == c]['speedup']) if c != default else float('nan')} for c in cols]
    df = pd.concat([df, pd.DataFrame(geo)], ignore_index=True)
    os.makedirs(out, exist_ok=True)
    csv_path = os.path.join(out, 'e8_main_table.csv')
    df.to_csv(csv_path, index=False, float_format='%.6g')

    def cell(b, c):
        r = df[(df.bench == b) & (df.config == c)].iloc[0]
        if math.isnan(r['mean_s']):
            s = 'n/a'
        elif c == default:
            s = f'{r["mean_s"]:.2f}'
        else:
            s = f'{r["mean_s"]:.2f} ({r["speedup"]:.2f}x)'
        return s, r['mean_s'], int(r['n_failed'])

    lines = [r'\begin{table}[t]', r'    \centering',
             r'    \caption{Average Execution Time and Speedup of ' + tex(default) + ' at '
             + '/'.join(str(t) for t in threads) + r' Threads (E8)}',
             r'    \label{tab:e8_main}', r'    \resizebox{\columnwidth}{!}{%', r'    \begin{threeparttable}',
             r'        \begin{tabular}{l|' + 'c' * len(cols) + '}', r'            \hline',
             r'            \textbf{Benchmark} & ' + ' & '.join(r'\textbf{' + tex(c) + '}' for c in cols)
             + r' \\', r'            \hline']
    for b in benches:
        cells = [cell(b, c) for c in cols]
        ranked = sorted((m, i) for i, (_, m, _) in enumerate(cells) if not math.isnan(m))
        out_cells = []
        for i, (s, m, nf) in enumerate(cells):
            if nf:
                s += rf'$^{{\dagger{nf}}}$'
            if ranked and i == ranked[0][1]:
                s = r'\textbf{' + s + '}'
            elif len(ranked) > 1 and i == ranked[1][1]:
                s = r'\underline{' + s + '}'
            out_cells.append(s)
        lines.append(f'            {tex(b)} & ' + ' & '.join(out_cells) + r' \\')
    g = df[df.bench == 'GEOMEAN'].set_index('config')
    lines += [r'            \hline',
              r'            Geomean Speedup & ' + ' & '.join(
                  f'{g.loc[c, "speedup"]:.2f}x' if c != default else '-' for c in cols) + r' \\',
              r'            Failed runs & ' + ' & '.join(
                  f'{int(g.loc[c, "n_failed"])}/{int(g.loc[c, "n_failed"] + g.loc[c, "n_ok"])}' for c in cols)
              + r' \\']
    n_rej = int(g['n_rejected'].sum())
    if n_rej:
        # I1: shown, but not as failures of the configuration the block is named after
        lines.append(r'            Rejected (CONFIG mismatch) & '
                     + ' & '.join(str(int(g.loc[c, 'n_rejected'])) for c in cols) + r' \\')
    lines += [r'            \hline', r'        \end{tabular}', r'    \begin{tablenotes}',
              r'    \item[] Note: mean execution time (s) over complete runs and speedup (x) of '
              + tex(default) + r' over each configuration (time of the configuration / time of '
              + tex(default) + r'). Bold: fastest, underlined: second fastest. $^{\dagger k}$: $k$ failed '
              r'runs left out of the mean. Uninstrumented builds (E8).'
              + (r' Rejected: blocks whose CONFIG line did not match the configuration (a build '
                 r'or provenance event, not a run of that configuration); not counted as failed runs.' if n_rej else ''),
              r'    \end{tablenotes}', r'    \end{threeparttable}', r'    }', r'\end{table}']
    tex_path = os.path.join(out, 'e8_main_table.tex')
    with open(tex_path, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    return [csv_path, tex_path]


# ---------------------------------------------------------------------------------------
# E1 policies: time relative to switch_laf_CI, and PSCR
# ---------------------------------------------------------------------------------------

def heat(ax, M, rows, cols, cmap, norm, fmt, notes=None, rotate=True):
    im = ax.imshow(M, aspect='auto', cmap=cmap, norm=norm)
    ax.set_xticks(range(len(cols)), cols, rotation=40 if rotate else 0, ha='right' if rotate else 'center')
    ax.set_yticks(range(len(rows)), rows)
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    for i in range(len(rows)):
        for j in range(len(cols)):
            v = M[i, j]
            txt = 'n/a' if np.isnan(v) else fmt(v)
            if notes and notes.get((i, j)):
                txt += f'\n{notes[(i, j)]}'
            rgba = im.cmap(im.norm(v)) if not np.isnan(v) else (1, 1, 1, 1)
            lum = 0.2126 * rgba[0] + 0.7152 * rgba[1] + 0.0722 * rgba[2]
            ax.text(j, i, txt, ha='center', va='center', fontsize=6,
                    color='#ffffff' if lum < 0.45 else INK)
    return im


def e1_policies(D, out):
    runs = D.runs('E1')
    good = ok_only(runs)
    tags = [t for t in E1_ORDER if t in set(runs['tag'])] + \
        sorted(t for t in set(runs['tag']) if t not in E1_ORDER)
    benches = order_benches(runs['bench'].unique())
    ref = 'switch_laf_CI' if 'switch_laf_CI' in tags else tags[0]
    mean = good.groupby(['tag', 'bench'])['time_s'].mean()
    fails = failed_counts(runs)
    cols = benches + ['geomean']
    R = np.full((len(tags), len(cols)), np.nan)
    notes = {}
    for i, t in enumerate(tags):
        rel = []
        for j, b in enumerate(benches):
            if (t, b) in mean and (ref, b) in mean:
                R[i, j] = mean[(t, b)] / mean[(ref, b)]
                rel.append(R[i, j])
            if fails.get((t, b)):
                notes[(i, j)] = f'{fails[(t, b)]} failed'
        R[i, -1] = gmean(rel)
    pscr = D.get('pscr')
    pscr = pscr[pscr['run_id'].isin(set(good['run_id']))]
    pm = pscr.groupby(['tag', 'bench'])['pscr'].mean()
    Pm = np.full((len(tags), len(benches)), np.nan)
    for i, t in enumerate(tags):
        for j, b in enumerate(benches):
            if (t, b) in pm:
                Pm[i, j] = pm[(t, b)]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.2, 0.28 * len(tags) + 1.6),
                                 gridspec_kw={'width_ratios': [len(cols), len(benches)]})
    vals = R[~np.isnan(R)]
    span = max(0.05, float(np.max(np.abs(np.log2(vals))))) if vals.size else 0.1
    norm = TwoSlopeNorm(vcenter=1.0, vmin=2 ** -span, vmax=2 ** span)
    im = heat(a1, R, [disp(t) for t in tags], cols, DIVERGING.reversed(), norm, lambda v: f'{v:.2f}', notes)
    fig.colorbar(im, ax=a1, fraction=0.04, pad=0.02).set_label(f'time / {ref} time (lower: faster)')
    a1.set_title(f'(a) mean time / {ref} time')
    im2 = heat(a2, Pm, [disp(t) for t in tags], benches, SEQUENTIAL, plt.Normalize(0, 1), lambda v: f'{v:.2f}')
    a2.set_yticklabels([])
    fig.colorbar(im2, ax=a2, fraction=0.04, pad=0.02).set_label('PSCR: commits after a switch / switches')
    a2.set_title('(b) post-switch commit rate')
    threads = '/'.join(str(t) for t in sorted(runs['threads'].unique()))
    nf = int((~runs['ok']).sum())
    fig.suptitle(f'E1: switching policies, {threads} threads, cmax=5', x=0.0, ha='left', fontsize=9)
    note(fig, f'E1 builds carry the PSCR counters (SWITCH_STM_METRIC_PROFILE, about +3% time): compare '
              f'within E1 only; E8 holds the uninstrumented times. Means over complete runs; {nf} failed '
              f'runs left out (cells say how many).')
    fig.tight_layout()
    return save(fig, out, 'e1_policies')


# ---------------------------------------------------------------------------------------
# E3 latency: pooled histograms
# ---------------------------------------------------------------------------------------

def bucket_upper(idx):
    if idx < 32:
        return idx
    major = (idx - 32) // 32 + 5
    sub = (idx - 32) % 32
    return ((32 + sub) << (major - 5)) + (1 << (major - 5)) - 1


def pooled(D):
    """Pooled (over complete runs) histograms per (bench, tag, metric): {idx: count}, n, max."""
    runs = D.runs('E3')
    okids = set(runs[runs['ok']]['run_id'])
    h = D.exp('lat_hist', 'E3')
    h = h[h['run_id'].isin(okids)]
    s = D.exp('lat', 'E3')
    s = s[s['run_id'].isin(okids)]
    if h.empty:
        raise NoData('lat_hist.csv has no complete E3 runs')
    agg = h.groupby(['bench', 'tag', 'metric', 'idx'])['count'].sum()
    vmax = s.groupby(['bench', 'tag', 'metric'])['max'].max()
    wsum = (s['mean'] * s['n']).groupby([s['bench'], s['tag'], s['metric']]).sum()
    nsum = s.groupby(['bench', 'tag', 'metric'])['n'].sum()
    out = {}
    for (b, t, m), grp in agg.groupby(level=[0, 1, 2]):
        out[(b, t, m)] = {'hist': {int(k[3]): int(v) for k, v in grp.items()}, 'max': int(vmax[(b, t, m)]),
                          'n': int(nsum[(b, t, m)]), 'mean': float(wsum[(b, t, m)] / nsum[(b, t, m)])
                          if nsum[(b, t, m)] else 0.0}
    return runs, out


def quantile(hist, q, vmax):
    n = sum(hist.values())
    if n == 0:
        return 0
    rank, cum = max(1, math.ceil(q * n)), 0
    for idx in sorted(hist):
        cum += hist[idx]
        if cum >= rank:
            return min(bucket_upper(idx), vmax)
    return vmax


def e3_cdf(D, out):
    runs, P = pooled(D)
    present = {b for b, _, _ in P}
    benches = [b for b in E3_CDF_BENCHES if b in present] or order_benches(present)[:4]
    tags = order_tags({t for _, t, _ in P})
    fig, axes = plt.subplots(1, len(benches), figsize=(1.9 * len(benches) + 0.6, 2.2), squeeze=False)
    for ax, b in zip(axes[0], benches):
        for t in tags:
            d = P.get((b, t, 'L'))
            if not d:
                continue
            idx = sorted(d['hist'])
            x = np.array([max(min(bucket_upper(i), d['max']), 1) for i in idx]) / 1000.0
            y = np.cumsum([d['hist'][i] for i in idx]) / sum(d['hist'].values())
            ax.step(np.r_[x[0], x], np.r_[0, y], where='post', color=color(t), label=disp(t),
                    linewidth=1.3)
        ax.set_xscale('log')
        ax.set_ylim(0, 1.02)
        ax.set_title(b)
        ax.set_xlabel('latency L (us, log)')
    axes[0][0].set_ylabel('fraction of committed transactions')
    handles, labels = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='upper center', ncol=min(len(labels), 4), bbox_to_anchor=(0.5, 1.12))
    nf = failed_counts(runs)
    nft = sum(v for (t, b), v in nf.items() if b in benches)
    note(fig, 'E3: L = commit time - first-attempt start, per committed transaction instance, pooled over '
              f'complete runs (STM_LATENCY_PROFILE histograms, <=3% bucket error). {nft} failed runs left out.')
    fig.tight_layout()
    return save(fig, out, 'e3_cdf')


def e3_table(D, out):
    runs, P = pooled(D)
    nok = runs[runs['ok']].groupby(['bench', 'tag']).size().to_dict()
    nf = failed_counts(runs)
    rows = []
    for (b, t, m), d in P.items():
        if m not in ('L', 'W'):
            continue
        q = {f'p{k}': quantile(d['hist'], p, d['max']) / 1000.0
             for k, p in (('50', 0.5), ('90', 0.9), ('99', 0.99), ('999', 0.999))}
        rows.append(dict(bench=b, config=t, metric=m, n=d['n'], mean_us=d['mean'] / 1000.0,
                         p50_us=q['p50'], p90_us=q['p90'], p99_us=q['p99'], p999_us=q['p999'],
                         max_us=d['max'] / 1000.0, runs_ok=nok.get((b, t), 0), runs_failed=nf.get((t, b), 0)))
    df = pd.DataFrame(rows)
    df['_b'] = df['bench'].map({b: i for i, b in enumerate(order_benches(df['bench'].unique()))})
    df['_t'] = df['config'].map({t: i for i, t in enumerate(order_tags(df['config'].unique()))})
    df = df.sort_values(['_b', '_t', 'metric']).drop(columns=['_b', '_t'])
    os.makedirs(out, exist_ok=True)
    csv_path = os.path.join(out, 'e3_table.csv')
    df.to_csv(csv_path, index=False, float_format='%.6g')
    lines = [r'\begin{table}[t]', r'    \centering',
             r'    \caption{Per-transaction latency $L$ and PCA waiting time $W$ ($\mu$s) (E3)}',
             r'    \label{tab:e3_latency}', r'    \resizebox{\columnwidth}{!}{%',
             r'    \begin{tabular}{ll|rrr|rrr|r}', r'        \hline',
             r'        \textbf{Benchmark} & \textbf{Configuration} & \multicolumn{3}{c|}{$L$} & '
             r'\multicolumn{3}{c|}{$W$} & \textbf{Failed} \\',
             r'         & & p50 & p99 & p99.9 & p50 & p99 & p99.9 & \\', r'        \hline']
    prev = None
    for (b, t), g in df.groupby(['bench', 'config'], sort=False):
        g = g.set_index('metric')
        vals = []
        for m in ('L', 'W'):
            vals += [f'{g.loc[m, k]:.1f}' if m in g.index else '-' for k in ('p50_us', 'p99_us', 'p999_us')]
        r = g.iloc[0]
        lines.append(f'        {tex(b) if b != prev else ""} & {tex(t)} & ' + ' & '.join(vals) +
                     f' & {int(r["runs_failed"])}/{int(r["runs_failed"] + r["runs_ok"])}' + r' \\')
        prev = b
    lines += [r'        \hline', r'    \end{tabular}', r'    }', r'\end{table}']
    tex_path = os.path.join(out, 'e3_table.tex')
    with open(tex_path, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    return [csv_path, tex_path]


# ---------------------------------------------------------------------------------------
# E4 time series
# ---------------------------------------------------------------------------------------

def representative(good):
    """The complete run whose time is closest to the median of its configuration."""
    med = good['time_s'].median()
    return good.iloc[(good['time_s'] - med).abs().argsort().iloc[0]]


def binned_rate(t_us, c, bin_s=0.1):
    t = np.asarray(t_us, float) / 1e6
    c = np.asarray(c, float)
    if len(t) < 2 or t[-1] <= t[0]:
        return np.array([]), np.array([])
    edges = np.arange(t[0], t[-1] + bin_s, bin_s)
    if len(edges) < 2:
        edges = np.array([t[0], t[-1]])
    ce = np.interp(edges, t, c)
    return (edges[:-1] + edges[1:]) / 2, np.diff(ce) / np.diff(edges)


def e4_timeseries(D, out):
    runs = D.runs('E4')
    good = ok_only(runs)
    ts = D.exp('ts', 'E4')
    benches = [b for b in ['intruder', 'yada', 'vacation_high', 'genome', 'kmeans_high']
               if b in set(good['bench'])] + \
        [b for b in order_benches(good['bench'].unique()) if b not in
         ['intruder', 'yada', 'vacation_high', 'genome', 'kmeans_high']]
    if not benches:
        raise NoData('no complete E4 runs')
    has_mcats = 'mcats' in set(good['tag'])
    fig, axes = plt.subplots(2 if has_mcats else 1, len(benches), figsize=(2.3 * len(benches) + 0.4, 3.4),
                             squeeze=False, sharex='col',
                             gridspec_kw={'height_ratios': [3, 1]} if has_mcats else None)
    nf = failed_counts(runs)
    for j, b in enumerate(benches):
        ax = axes[0][j]
        gb = good[good['bench'] == b]
        for t in order_tags(gb['tag'].unique()):
            r = representative(gb[gb['tag'] == t])
            s = ts[ts['run_id'] == r['run_id']].sort_values('t_us')
            x, y = binned_rate(s['t_us'], s['commits'])
            ax.plot(x, y / 1e6, color=color(t), label=disp(t), linewidth=1.2)
            if t == 'mcats' and has_mcats:
                axes[1][j].step(s['t_us'] / 1e6, s['extra1'], where='post', color=color(t), linewidth=1.2)
        fails = sum(v for (t, bb), v in nf.items() if bb == b)
        ax.set_title(b + (f'  ({fails} failed runs)' if fails else ''))
        if j == 0:
            ax.set_ylabel('throughput (M commits/s)')
        ax.set_ylim(bottom=0)
        (axes[1][j] if has_mcats else ax).set_xlabel('time since stm_init (s)')
        if has_mcats:
            axes[1][j].set_ylim(bottom=0)
            if j == 0:
                axes[1][j].set_ylabel('MCATS\nmax_admitted')
    handles, labels = {}, {}
    for ax in axes[0]:
        for h, l in zip(*ax.get_legend_handles_labels()):
            handles.setdefault(l, h)
    labels = order_tags([l for l in handles if l in CONFIG_COLOR] + [l for l in handles if l not in CONFIG_COLOR])
    fig.legend([handles[l] for l in labels], labels, loc='upper center', ncol=min(len(labels), 7),
               bbox_to_anchor=(0.5, 1.08))
    note(fig, 'E4 (STM_THROUGHPUT_SAMPLE, 10 ms samples, 100 ms bins): for each configuration the complete run '
              'closest to its median time. MCATS max_admitted is shown in its own panel (no second y axis).')
    fig.tight_layout()
    return save(fig, out, 'e4_timeseries')


# ---------------------------------------------------------------------------------------
# E5 switch costs (M1-M4)
# ---------------------------------------------------------------------------------------

def e5_switch_costs(D, out):
    mb = D.get('mb')
    if mb.empty:
        raise NoData('mb.csv has no rows (parse E5)')
    hosts = sorted(mb['host'].astype(str).unique())
    if len(hosts) > 1:
        raise NoData(f'mb.csv has several hosts {hosts}; pass --host')
    mb = mb.copy()
    mb['param'] = mb['param'].astype(str)
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 5.0))
    # (a) M1: switch vs scale baselines
    ax = axes[0][0]
    m1 = mb[mb['bench'] == 'm1']
    items = [('call', '0', 'function call'), ('cas', '0', 'CAS'), ('rand_call', '0', 'rand()'),
             ('aco_private_stack', '5', 'libaco switch (cmax=5)'),
             ('aco_shared_stack_depth', '0', 'shared stack, 0 KB'),
             ('aco_shared_stack_depth', '4096', 'shared stack, 4 KB'),
             ('aco_shared_stack_depth', '65536', 'shared stack, 64 KB'),
             ('sched_yield', '0', 'sched_yield()'), ('signal_self', '0', 'self-signal'),
             ('condvar_pingpong', '0', 'condvar ping-pong')]
    rows = [(lab, m1[(m1['variant'] == v) & (m1['param'] == p)]) for v, p, lab in items]
    rows = [(lab, r.iloc[0]) for lab, r in rows if not r.empty]
    y = np.arange(len(rows))
    ax.barh(y, [r['median'] for _, r in rows], xerr=[r['iqr'] / 2 for _, r in rows], height=0.6,
            color=[SLOTS[0] if 'libaco switch' in lab else '#9dc8f7' for lab, _ in rows],
            error_kw={'elinewidth': 0.6, 'ecolor': INK2})
    ax.set_yticks(y, [lab for lab, _ in rows])
    ax.invert_yaxis()
    ax.set_xscale('log')
    ax.set_xlabel('ns per operation (median, log)')
    ax.set_title('(a) M1: switch cost and OS-level baselines')
    for yi, (_, r) in zip(y, rows):
        ax.text(r['median'] * 1.15, yi, f'{r["median"]:.3g}', va='center', fontsize=6, color=INK)
    # (b) M2: decision cost vs cmax
    ax = axes[0][1]
    m2 = mb[mb['bench'] == 'm2']
    series = [(f'policy{p}', name) for p, name in enumerate(['rnd', 'seq', 'laf', 'maf'])] + \
        [(f'policy{p}_hit0', f'{name} (0% conflicts)') for p, name in ((4, 'rndpc'), (5, 'lafpc'), (6, 'lafb'))]
    for k, (v, name) in enumerate(series):
        s = m2[m2['variant'] == v].copy()
        if s.empty:
            continue
        s['c'] = s['param'].astype(int)
        s = s.sort_values('c')
        ax.plot(s['c'], s['median'], marker='o', color=SLOTS[k], label=name)
    ax.set_xlabel('cmax (coroutines per thread)')
    ax.set_ylabel('ns per decision (median)')
    ax.set_title('(b) M2: switcher decision cost')
    ax.set_ylim(0, max(1.0, m2['median'].max()) * 1.55)
    ax.legend(ncol=3, loc='upper center', bbox_to_anchor=(0.56, 1.0), fontsize=6)
    # (c) M3: check / copy vs N
    ax = axes[1][0]
    m3 = mb[mb['bench'] == 'm3']
    for k, (v, name) in enumerate([('check_hot', 'conflict check, hot'), ('check_cold', 'conflict check, cold'),
                                   ('copy_hot', 'pred-set copy, hot'), ('copy_cold', 'pred-set copy, cold')]):
        s = m3[m3['variant'] == v].copy()
        if s.empty:
            continue
        s['n'] = s['param'].astype(float)
        s = s.sort_values('n')
        ax.plot(s['n'], s['median'], marker='o', color=SLOTS[k], label=name,
                linestyle='-' if 'hot' in v else '--')
    ax.set_xscale('log', base=2)
    ax.set_yscale('log')
    ax.set_xlabel('N entries (check: N per pred set)')
    ax.set_ylabel('ns (median, log)')
    ax.set_title('(c) M3: conflict check and pred-set copy')
    ax.legend(loc='lower right', fontsize=6)
    # (d) M4: measured vs predicted per-abort cost
    ax = axes[1][1]
    m4 = D.get('m4')
    if m4.empty:
        ax.text(0.5, 0.5, 'no E6m4 data (M4)', ha='center', va='center', transform=ax.transAxes, color=INK2)
        ax.set_axis_off()
    else:
        for k, (tag, g) in enumerate(m4.groupby('tag', sort=False)):
            g = g.sort_values('rw')
            c = color(tag)
            ax.fill_between(g['rw'], g['pred_hot_ns'] * 0.75, g['pred_hot_ns'] * 1.25, color=c, alpha=0.15,
                            linewidth=0)
            ax.plot(g['rw'], g['pred_hot_ns'], color=c, linestyle='--', label=f'{disp(tag)}: predicted (R18, hot)')
            nfail = int((g['verdict'] == 'FAIL').sum())
            ax.plot(g['rw'], g['delta_meas_ns'], color=c, marker=MARKERS.get(tag, 'o'), linestyle='-',
                    label=f'{disp(tag)}: measured ({nfail} of {len(g)} FAIL)')
        ax.set_xscale('log', base=2)
        ax.set_yscale('symlog', linthresh=10)
        ax.axhline(0, color=AXIS, linewidth=0.8)
        ax.set_xlabel('R+W (txbench accesses per transaction)')
        ax.set_ylabel('ns per abort (symlog)')
        ax.set_title('(d) M4: per-abort switch cost, 1 thread (band: +-25%)')
        ax.legend(fontsize=6, loc='lower right')
    note(fig, f'E5 on {hosts[0]}: medians of 30 repetitions, pinned; error bars: IQR. ns only (the TSC-tick '
              'column of mb.csv is not core cycles). M4: (median switch time - median suicide time) / median '
              'aborts of the switch runs, from E6m4 (txbench -F3), against m1 + m2 + m3 + rand().')
    fig.tight_layout()
    return save(fig, out, 'e5_switch_costs')


# ---------------------------------------------------------------------------------------
# E6
# ---------------------------------------------------------------------------------------

def e6_heatmap(D, out):
    runs = D.runs('E6m6')
    good = ok_only(runs).copy()
    good = good[good['bench'].str.match(r'^txbench_rw\d+_s\d+_z\d+$')]
    if good.empty:
        raise NoData('no complete E6m6 runs')
    p = good['bench'].str.extract(r'rw(\d+)_s(\d+)_z(\d+)').astype(int)
    good[['rw', 's', 'z']] = p.values
    med = good.groupby(['tag', 'rw', 's', 'z'])['time_s'].median()
    nf = failed_counts(runs)
    tags = [t for t in order_tags(good['tag'].unique()) if t != 'suicide']
    rws = sorted(good['rw'].unique())
    cols = sorted({(s, z) for s, z in zip(good['s'], good['z'])})
    fig, axes = plt.subplots(1, len(tags), figsize=(1.0 + 0.55 * len(cols) * len(tags) + 0.4 * len(tags),
                                                    0.32 * len(rws) + 1.6), squeeze=False)
    mats = []
    for t in tags:
        M = np.full((len(rws), len(cols)), np.nan)
        notes = {}
        for i, rw in enumerate(rws):
            for j, (s, z) in enumerate(cols):
                if (t, rw, s, z) in med and ('suicide', rw, s, z) in med:
                    M[i, j] = med[('suicide', rw, s, z)] / med[(t, rw, s, z)]
                k = nf.get((t, f'txbench_rw{rw}_s{s}_z{z}'), 0)
                if k:
                    notes[(i, j)] = f'{k} failed'
        mats.append((M, notes))
    vals = np.concatenate([M[~np.isnan(M)] for M, _ in mats]) if mats else np.array([])
    span = max(0.05, float(np.max(np.abs(np.log2(vals))))) if vals.size else 0.1
    norm = TwoSlopeNorm(vcenter=1.0, vmin=2 ** -span, vmax=2 ** span)
    collabels = [f'S=2^{s}\n\u03b8={z / 100:g}' for s, z in cols]
    for k, (ax, t, (M, notes)) in enumerate(zip(axes[0], tags, mats)):
        im = heat(ax, M, [str(r) for r in rws], collabels, DIVERGING, norm, lambda v: f'{v:.2f}', notes,
                  rotate=False)
        ax.set_title(disp(t))
        if k == 0:
            ax.set_ylabel('R+W per transaction')
        else:
            ax.set_yticklabels([])
    fig.subplots_adjust(bottom=0.22, wspace=0.08)
    fig.colorbar(im, ax=list(axes[0]), fraction=0.03, pad=0.02).set_label('speedup over suicide (median time)')
    threads = '/'.join(str(x) for x in sorted(runs['threads'].unique()))
    note(fig, f'E6 M6 (txbench, {threads} threads): median suicide time / median time of the configuration, '
              'complete runs only. Blue: faster than suicide.')
    return save(fig, out, 'e6_heatmap')


def e6_ablation(D, out):
    runs = D.runs('E6abl')
    good = ok_only(runs)
    mean = good.groupby(['tag', 'bench'])['time_s'].mean()
    benches = order_benches(good['bench'].unique())
    tags = [t for t in order_tags(good['tag'].unique()) if t != 'suicide']
    if 'suicide' not in set(good['tag']) or not tags:
        raise NoData('E6abl needs complete suicide runs and at least one other configuration')
    nf = failed_counts(runs)
    cols = benches + ['geomean']
    fig, ax = plt.subplots(figsize=(max(3.5, 0.55 * len(cols) * len(tags) / 2 + 1.5), 2.6))
    w = 0.8 / len(tags)
    for k, t in enumerate(tags):
        sp = [mean[('suicide', b)] / mean[(t, b)] if (t, b) in mean and ('suicide', b) in mean else np.nan
              for b in benches]
        sp.append(gmean(sp))
        x = np.arange(len(cols)) + (k - (len(tags) - 1) / 2) * w
        nft = sum(v for (tt, b), v in nf.items() if tt == t)
        ax.bar(x, sp, width=w * 0.9, color=color(t), label=disp(t) + (f' ({nft} failed runs)' if nft else ''))
    nfs = sum(v for (tt, b), v in nf.items() if tt == 'suicide')
    ax.axhline(1.0, color=INK2, linewidth=0.8)
    ax.set_xticks(range(len(cols)), cols, rotation=30, ha='right')
    ax.set_ylabel('speedup over suicide (mean time)')
    ax.legend(loc='upper left', ncol=1)
    threads = '/'.join(str(x) for x in sorted(runs['threads'].unique()))
    ax.set_title(f'E6 ablation, {threads} threads: waiting and back-off (cmax=1) vs switching (cmax=5)')
    note(fig, 'Means over complete runs; suicide is the baseline (1.0)' +
         (f'; {nfs} failed suicide runs left out.' if nfs else '.'))
    fig.tight_layout()
    return save(fig, out, 'e6_ablation')


# ---------------------------------------------------------------------------------------
# E9cmax: one extra coroutine or none, over the thread counts
# ---------------------------------------------------------------------------------------

def legacy_suicide(log_dir):
    """bench, threads, time_s of every complete block of log_dir/suicide_<threads>.stm: logs as
    simulation.py writes them (no CONFIG line), read with tables/generate_csv.py's parser."""
    files = [(int(m.group(1)), p) for p in sorted(glob.glob(os.path.join(log_dir, 'suicide_*.stm')))
             for m in [re.fullmatch(r'suicide_(\d+)\.stm', os.path.basename(p))] if m]
    if not files:
        raise NoData(f'no suicide_<threads>.stm in {log_dir}')
    # by path: a plain 'import tables' can resolve to PyTables
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tables',
                        'generate_csv.py')
    spec = importlib.util.spec_from_file_location('generate_csv', path)
    gc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gc)
    rows = []
    for threads, p in files:
        with open(p, errors='replace') as f:
            rows += [(b['benchmark'], threads, b['time']) for b in gc.parse_blocks(f.read())]
    return pd.DataFrame(rows, columns=['bench', 'threads', 'time_s'])


def e9_reused(all_runs, host, top, reuse_host=None):
    """(rows, host): the complete E9_REUSE_EXP runs of E9_REUSE_TAGS at `top` threads, and the
    host they come from: reuse_host if given, else `host` if it has such rows, else the one other
    host that has them (a new EPYC instance has a new hostname). No such rows: (empty, '')."""
    df = all_runs[(all_runs['exp'] == E9_REUSE_EXP) & all_runs['ok'] & (all_runs['threads'] == top)
                  & all_runs['tag'].isin(E9_REUSE_TAGS)]
    hosts = sorted(df['host'].astype(str).unique())
    if reuse_host is not None:
        if reuse_host not in hosts:
            raise NoData(f'--reuse-host {reuse_host}: no complete {E9_REUSE_EXP} runs at {top} threads '
                         f'(hosts that have them: {hosts})')
        pick = reuse_host
    elif not hosts:
        return df, ''
    elif host in hosts:
        pick = host
    elif len(hosts) == 1:
        pick = hosts[0]
    else:
        raise NoData(f'{E9_REUSE_EXP} runs at {top} threads on several hosts {hosts}, none of them '
                     f'{host}; pass --reuse-host')
    return df[df['host'].astype(str) == pick], pick


def e9_speedups(sweep, reused, baseline):
    """One row per (tag, bench, threads) of the complete runs in `sweep` and `reused`:
    speedup = median baseline time / median time, both at that benchmark and thread count
    (baseline: bench, threads, time_s rows). A point without a baseline is left out. vs_cmax1 is
    the same ratio against sweep's E9_CONTROL, whatever the baseline: it needs no other data."""
    key = ['bench', 'threads']
    base = baseline.groupby(key)['time_s'].median()
    ctrl = sweep[sweep['tag'] == E9_CONTROL].groupby(key)['time_s'].median()
    rows = []
    for is_reused, df in ((False, sweep), (True, reused)):
        if df.empty:
            continue
        for (tag, b, t), g in df.groupby(['tag'] + key, sort=False)['time_s']:
            if (b, t) not in base.index:
                continue
            m = float(g.median())
            rows.append({'tag': tag, 'bench': b, 'threads': int(t), 'n': len(g), 'median_s': m,
                         'speedup': float(base[(b, t)]) / m,
                         'vs_cmax1': float(ctrl[(b, t)]) / m if (b, t) in ctrl.index else float('nan'),
                         'reused': is_reused})
    return pd.DataFrame(rows, columns=['tag', 'bench', 'threads', 'n', 'median_s', 'speedup',
                                       'vs_cmax1', 'reused'])


def e9_label(tag, reused):
    if not reused:
        return disp(tag)
    return f"{disp(tag) if '_cmax' in tag else tag + ' (cmax=5)'}, {E9_REUSE_EXP}"


def e9_note(host, denom, suicide_logs, src, top, markers, dropped, empty, failed):
    """The text under the figure. src: the host of the reused runs ('' = none in the CSVs);
    markers: how many reused points are drawn; dropped: points without a `denom` time; empty:
    the benchmarks without any point; failed: the failed runs."""
    text = (f'E9cmax on {host}: medians of complete runs; y = median {denom} time / median time at the '
            'same benchmark and thread count. cmax=1 has no coroutine to switch to, cmax=2 has one.')
    if suicide_logs:
        text += (f' Suicide times: legacy logs in {suicide_logs} (another campaign: other commit and '
                 'session), so the level is approximate; the order of the lines does not depend on it.')
    if markers:
        text += (f' Hollow markers: {E9_REUSE_EXP} runs' + (f' of host {src}' if src != host else '') +
                 f' at {top} threads, not rerun.')
    elif src:
        text += f' The {E9_REUSE_EXP} runs at {top} threads have no {denom} time: no reference markers.'
    else:
        text += f' No {E9_REUSE_EXP} runs at {top} threads in the CSVs: no reference markers.'
    if dropped:
        text += (f' {dropped} points without a {denom} time left out'
                 + (f' (every point of {", ".join(empty)})' if empty else '') + '.')
    if failed:
        text += f' {failed} failed runs left out.'
    return text


def e9_figure(sp, benches, counts, denom):
    """One panel per benchmark of `benches`, x = the thread counts `counts`: a line per swept
    configuration of `sp` (e9_speedups), with a gap where a thread count has no point, and a
    hollow marker per reused configuration. A benchmark without any point keeps its panel, which
    says so."""
    swept = [t for t in E9_SWEPT if t in set(sp['tag'])] + \
        sorted(set(sp[~sp['reused']]['tag']) - set(E9_SWEPT))
    col = dict(zip(swept, SLOTS))
    mark = dict(zip(swept, ['o', 's', '^', 'v', 'P', 'X']))
    ncols = min(5, len(benches))
    nrows = math.ceil(len(benches) / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(2.0 * ncols + 0.6, 1.75 * nrows + 0.7), squeeze=False)
    handles = {}
    for ax, b in zip(axes.flat, benches):
        rb = sp[sp['bench'] == b]
        ax.axhline(1.0, color=INK2, linewidth=0.8)
        for t in swept:
            g = rb[(rb['tag'] == t) & ~rb['reused']]
            if not g.empty:
                y = g.set_index('threads')['speedup'].reindex(counts)
                handles[e9_label(t, False)], = ax.plot(counts, y, color=col[t], marker=mark[t])
        for t in E9_REUSE_TAGS:
            g = rb[(rb['tag'] == t) & rb['reused']]
            if not g.empty:
                handles[e9_label(t, True)], = ax.plot(g['threads'], g['speedup'], linestyle='none',
                                                      marker=MARKERS.get(t, 'D'), markersize=5.5,
                                                      markerfacecolor='white', markeredgecolor=color(t),
                                                      markeredgewidth=1.2, zorder=3)
        if rb.empty:
            ax.text(0.5, 0.5, f'no time of\n{denom}', transform=ax.transAxes, ha='center', va='center',
                    color=INK2)
        ax.set_xscale('log', base=2)
        ax.set_xlim(counts[0] / 1.4, counts[-1] * 1.4)
        ax.set_xticks(counts, [str(c) for c in counts])
        ax.minorticks_off()
        ax.set_title(b + ('\n(barrier: no switching)' if b in E9_BARRIER else ''))
    for ax in axes.flat[len(benches):]:
        ax.set_visible(False)
    for r in range(nrows):
        axes[r][0].set_ylabel(f'speedup over\n{denom}')
    for ax in axes[-1]:
        ax.set_xlabel('threads')
    fig.legend(list(handles.values()), list(handles), loc='lower center', bbox_to_anchor=(0.5, 1.0),
               ncol=min(3, len(handles)))
    return fig


def e9_cmax(D, out):
    runs = D.runs('E9cmax', one_thread_count=False)
    good = ok_only(runs)
    counts = sorted(int(t) for t in good['threads'].unique())
    if not counts:
        raise NoData('e9_cmax: no complete E9cmax run')
    if len(counts) < 2:
        raise NoData(f'e9_cmax needs complete runs at several thread counts, has only {counts[0]}'
                     + (': do not pass --threads' if D.threads is not None else ''))
    host, top = str(runs['host'].iloc[0]), counts[-1]
    reused, src = e9_reused(D.raw('runs'), host, top, D.reuse_host)
    reused = reused[reused['bench'].isin(set(good['bench']))]      # the sweep's benchmarks only
    if D.suicide_logs:
        baseline, denom = legacy_suicide(D.suicide_logs), 'suicide'
    else:
        baseline, denom = good[good['tag'] == E9_CONTROL], disp(E9_CONTROL)
    sp = e9_speedups(good, reused, baseline)
    if sp.empty:
        raise NoData(f'e9_cmax: no point has a {denom} time at its benchmark and thread count')
    key = ['tag', 'bench', 'threads']
    dropped = good.groupby(key).ngroups + reused.groupby(key).ngroups - len(sp)
    benches = order_benches(good['bench'].unique())
    empty = [b for b in benches if b not in set(sp['bench'])]
    fig = e9_figure(sp, benches, counts, denom)
    note(fig, e9_note(host, denom, D.suicide_logs, src, top, int(sp['reused'].sum()), dropped, empty,
                      sum(failed_counts(runs).values())))
    fig.tight_layout()
    paths = save(fig, out, 'e9_cmax')
    table = sp.assign(_b=sp['bench'].map({b: i for i, b in enumerate(benches)})) \
        .sort_values(['_b', 'threads', 'reused', 'tag'])
    path = os.path.join(out, 'e9_cmax.csv')
    table[['bench', 'threads', 'tag', 'n', 'median_s', 'speedup', 'vs_cmax1', 'reused']] \
        .to_csv(path, index=False, float_format='%.6g')
    return paths + [path]


# ---------------------------------------------------------------------------------------
# E7 MCATS
# ---------------------------------------------------------------------------------------

def untuned_counts(runs):
    """{(bench, threads): (k, n)}: of the n complete MCATS runs whose tuning-cycle count is known
    (runs.csv tuning_cycles), k finished no tuning cycle, so their admission limit never moved.
    Empty for a runs.csv without the column."""
    if 'tuning_cycles' not in runs.columns:
        return {}
    m = runs[(runs['tag'] == 'mcats') & runs['ok'] & runs['tuning_cycles'].notna()]
    return {(b, int(t)): (int((g == 0).sum()), len(g))
            for (b, t), g in m.groupby(['bench', 'threads'], sort=False)['tuning_cycles']}


def settle_label(settle_s):
    """The E7 label of one long benchmark from the settle_s of its complete MCATS runs. NaN is
    a run that never settles, so the count of runs that do is part of the label: a median alone
    would skip the NaNs and read as if every run had settled (final review 2, C-1)."""
    vals = [float(v) for v in settle_s]
    done = [v for v in vals if not math.isnan(v)]
    n, k = len(vals), len(done)
    if n == 0:
        return ''
    if k == 0:
        return f'settles:\nnever (0/{n})'
    med = float(np.median(done))
    if k == n:
        return f'settles at\n{med:.1f} s ({k}/{n})'
    return f'{k}/{n} settle,\nmedian {med:.1f} s'


def e7_mcats(D, out):
    runs = D.runs('E7', one_thread_count=False)
    good = ok_only(runs)
    sweep_all = runs[(runs['tag'] == 'mcats') & ~runs['bench'].str.endswith('_long')]
    longr = runs[runs['bench'].str.endswith('_long')]
    benches = order_benches(sweep_all['bench'].unique())
    ncol = min(5, max(1, len(benches)))
    nrow = math.ceil(len(benches) / ncol) if benches else 0
    has_long = not longr.empty
    fig = plt.figure(figsize=(7.2, 1.7 * nrow + (2.6 if has_long else 0) + 0.3))
    gs = fig.add_gridspec(nrow + (1 if has_long else 0), ncol, hspace=0.95, wspace=0.45,
                          height_ratios=[1] * nrow + ([1.7] if has_long else []))
    untuned = untuned_counts(sweep_all)
    for k, b in enumerate(benches):
        ax = fig.add_subplot(gs[k // ncol, k % ncol])
        rb = sweep_all[sweep_all['bench'] == b]
        g = rb[rb['ok']].groupby('threads')['time_s'].agg(['mean', 'std'])
        ax.errorbar(g.index, g['mean'], yerr=g['std'].fillna(0), color=color('mcats'), marker='o',
                    capsize=1.5, elinewidth=0.6)
        # I-1: a hollow marker where no complete run finished a tuning cycle; 'k/n untuned' where some did not
        ut = {thr: untuned.get((b, int(thr)), (0, 0)) for thr in g.index}
        never = [thr for thr in g.index if 0 < ut[thr][1] == ut[thr][0]]
        if never:
            ax.plot(never, [g['mean'][thr] for thr in never], linestyle='none', marker='o', zorder=3,
                    markerfacecolor='white', markeredgecolor=color('mcats'), gid='mcats-untuned')
        for thr, (k0, n) in ut.items():
            if 0 < k0 < n:
                ax.annotate(f'{k0}/{n} untuned', (thr, g['mean'][thr]), textcoords='offset points',
                            xytext=(0, -9), ha='center', fontsize=5.5, color=INK)
        counted = rb[~rejected_mask(rb)]           # I1: CONFIG-mismatch blocks are not runs
        fails = counted[~counted['ok']].groupby('threads').size()
        for thr, n in ({} if g.empty else fails).items():
            tot = int((counted['threads'] == thr).sum())
            yv = g['mean'].get(thr, np.nan)
            ax.annotate(f'{n}/{tot} failed', (thr, yv if not np.isnan(yv) else ax.get_ylim()[1]),
                        textcoords='offset points', xytext=(0, 6), ha='center', fontsize=5.5, color=INK)
        ax.set_xscale('log', base=2)
        thr_all = sorted(rb['threads'].unique())
        if g.empty:                # nothing to autoscale a log axis on: give it the sweep's range
            ax.set_xlim(thr_all[0] / 1.5, thr_all[-1] * 1.5)
            ax.text(0.5, 0.5, f'no complete run\n({int(fails.sum())} failed, {len(rb) - len(counted)} rejected)',
                    transform=ax.transAxes, ha='center', va='center', fontsize=5.5, color=INK)
        ax.set_xticks(thr_all, [str(x) for x in thr_all])
        ax.set_title(b, fontsize=7.5)
        ax.set_ylim(bottom=0)
        if k % ncol == 0:
            ax.set_ylabel('time (s)')
        if k // ncol == nrow - 1:
            ax.set_xlabel('threads')
    if has_long:
        ax = fig.add_subplot(gs[nrow, :])
        lb = order_benches(longr['bench'].unique())
        tags = [t for t in ['mcats', 'suicide', 'switch_laf_CI'] if t in set(longr['tag'])] + \
            sorted(t for t in set(longr['tag']) if t not in ('mcats', 'suicide', 'switch_laf_CI'))
        gl = good[good['bench'].isin(lb)]
        mean = gl.groupby(['tag', 'bench'])['time_s'].mean()
        settle = gl[gl['tag'] == 'mcats'].groupby('bench')['settle_s'].apply(list).to_dict() \
            if 'settle_s' in gl.columns else {}
        nf = failed_counts(longr)
        w = 0.8 / len(tags)
        for k, t in enumerate(tags):
            x = np.arange(len(lb)) + (k - (len(tags) - 1) / 2) * w
            ys = [mean.get((t, b), np.nan) for b in lb]
            nft = sum(v for (tt, b), v in nf.items() if tt == t)
            ax.bar(x, ys, width=w * 0.9, color=color(t), label=disp(t) + (f' ({nft} failed runs)' if nft else ''))
            if t == 'mcats':
                for xi, b, yv in zip(x, lb, ys):
                    lab = settle_label(settle.get(b, []))
                    if lab and not np.isnan(yv):
                        ax.text(xi, yv * 0.97, lab, ha='center', va='top', fontsize=6, color=INK)
        ax.set_xticks(range(len(lb)), lb)
        ax.set_ylabel('mean time (s)')
        thr = '/'.join(str(x) for x in sorted(longr['threads'].unique()))
        ax.set_title(f'long inputs at {thr} threads')
        ax.legend(loc='upper left', bbox_to_anchor=(1.0, 1.0), fontsize=6.5)
    fig.suptitle('E7: MCATS thread sweep (standard inputs) and long inputs', x=0.0, ha='left', fontsize=9)
    note(fig, 'Every E7 run has the throughput sampler on (STM_THROUGHPUT_SAMPLE), MCATS and SwitchSTM alike: '
              'these times are instrumented and are not comparable with E1 or E8. Means over complete runs; '
              'failed runs (e.g. MCATS yada crashes) are counted on the points. "settles": start of the final '
              '+-1 max_admitted stretch of >= 10 tuning cycles (runs.csv settle_s); k/n = complete MCATS runs '
              'that reach one, with the median over those k runs only. Hollow marker: no complete MCATS run at that '
              'thread count finished a tuning cycle (runs.csv tuning_cycles = 0), so its admission limit stayed '
              'at the initial value; "k/n untuned": k of n runs did not.')
    return save(fig, out, 'e7_mcats')


FUNCS = {'e8_main_table': e8_main_table, 'e1_policies': e1_policies, 'e3_cdf': e3_cdf, 'e3_table': e3_table,
         'e4_timeseries': e4_timeseries, 'e5_switch_costs': e5_switch_costs, 'e6_heatmap': e6_heatmap,
         'e6_ablation': e6_ablation, 'e7_mcats': e7_mcats, 'e9_cmax': e9_cmax}


# A figure of an experiment added after the first campaign (experiments.OPTIONAL): '--fig all'
# skips it when runs.csv has no row of that experiment. Asked for by name, it is an error as ever.
OPTIONAL_FIGURES = {'e9_cmax': 'E9cmax'}


def has_rows(D, exp):
    """Whether runs.csv has rows of `exp`, after --host and --threads."""
    try:
        return bool((D.get('runs')['exp'] == exp).any())
    except NoData:
        return True                        # no runs.csv: the figure says so


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('csv_dir')
    ap.add_argument('--fig', nargs='+', required=True,
                    help=' '.join(FIGURES) + f' or all ({" ".join(OPTIONAL_FIGURES)} only if it has runs)')
    ap.add_argument('--out', default=None, help='output directory (default <csv_dir>/figures)')
    ap.add_argument('--host', default=None, help='only this host\'s rows')
    ap.add_argument('--threads', type=int, default=None, help='only runs at this thread count')
    ap.add_argument('--reuse-host', default=None,
                    help='e9_cmax: take the reused E6abl runs from this host')
    ap.add_argument('--suicide-logs', default=None, metavar='DIR',
                    help='e9_cmax: divide by the suicide times of the legacy logs DIR/suicide_<threads>.stm '
                         '(default: by the in-phase cmax=1 control)')
    args = ap.parse_args(argv)
    names = FIGURES if args.fig == ['all'] else args.fig
    bad = [n for n in names if n not in FUNCS]
    if bad:
        ap.error(f'unknown figure(s) {bad}; expected {FIGURES} or all')
    out = args.out or os.path.join(args.csv_dir, 'figures')
    style()
    D = Data(args.csv_dir, args.host, args.threads, args.reuse_host, args.suicide_logs)
    rc = 0
    for n in names:
        if args.fig == ['all'] and n in OPTIONAL_FIGURES and not has_rows(D, OPTIONAL_FIGURES[n]):
            print(f'{n}: skipped (runs.csv has no {OPTIONAL_FIGURES[n]} rows)')
            continue
        try:
            paths = FUNCS[n](D, out)
        except NoData as e:
            print(f'{n}: ERROR: {e}', file=sys.stderr)
            rc = 2
            continue
        print(f'{n}: ' + ' '.join(paths))
    return rc


if __name__ == '__main__':
    sys.exit(main())
