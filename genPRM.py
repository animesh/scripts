# python genPRM.py --msms "L:/promec/TIMSTOF/LARS/2026/261216_kAMILA/combined/txt/msms.txt" --scans "L:/promec/TIMSTOF/LARS/2026/261216_kAMILA/combined/txt/accumulatedMsmsScans.txt" --out "261216_kAMILA_prm_transitions_relaxed.tsv" --skyline_out "261216_kAMILA_skyline_transitions_relaxed.csv" --pep 1.0 --min_score 0 --top_n 5
# Why these flags:
# - --scans (accumulatedMsmsScans.txt): supplies RT fallback, 1/K0 ion mobility, Average collision energy, and Scan m/z (used to infer heavy/light when MaxQuant 2.8 leaves Labeling state blank and to verify theoretical Precursor m/z).
# - --pep 1.0 --min_score 0: most relaxed thresholds so all non-decoy, non-contaminant PSMs are kept; --top_n 5 keeps the 5 most intense verified b/y transitions per precursor (with --fixed_cam auto detecting fixed Carbamidomethyl (C)).
# - --out & --skyline_out: writes both the full diagnostic TSV and a Skyline File > Import > Transition List CSV (bracketed structural mods, Label Type, explicit RT/CE/1/K0).
import argparse, os, re
from itertools import zip_longest
import numpy as np
import pandas as pd

PROTON = 1.0072764666
H2O = 18.010565
C13_DELTA = 1.003355

AA_MONO = {
    'A': 71.03711, 'R': 156.10111, 'N': 114.04293, 'D': 115.02694,
    'C': 103.00919, 'E': 129.04259, 'Q': 128.05858, 'G':  57.02146,
    'H': 137.05891, 'I': 113.08406, 'L': 113.08406, 'K': 128.09496,
    'M': 131.04049, 'F': 147.06841, 'P':  97.05276, 'S':  87.03203,
    'T': 101.04768, 'W': 186.07931, 'Y': 163.06333, 'V':  99.06841,
}

MOD_MASS = {
    'Oxidation (M)': 15.994915,
    'Carbamidomethyl (C)': 57.021464,
    'Deamidation (NQ)': 0.984016,
    'Phospho (ST)': 79.966331,
    'Phospho (STY)': 79.966331,
    'Acetyl (Protein N-term)': 42.010565,
    'Gln->pyro-Glu': -17.026549,
    'Glu->pyro-Glu': -18.010565,
}

SILAC_HEAVY = {'R': 10.008269, 'K': 8.014199}  # Arg10 (13C6,15N4), Lys8 (13C6,15N2)


def parse_modified_sequence(modseq, is_heavy=False, fixed_cam_c=False):
    seq = modseq.strip('_')
    residues, explicit_cam, unknown_mods = [], [], []
    pending, pending_cam, i = 0.0, False, 0
    while i < len(seq):
        if seq[i] == '(':
            depth, j = 0, i
            while j < len(seq):
                if seq[j] == '(':
                    depth += 1
                elif seq[j] == ')':
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            mod_str = seq[i+1:j]
            mod_low = mod_str.lower()
            extra = next((v for k, v in MOD_MASS.items() if k.lower() == mod_low), None)
            if extra is None:
                extra = next((v for k, v in MOD_MASS.items() if mod_low in k.lower()), None)
            if extra is None:
                unknown_mods.append(mod_str)
                extra = 0.0
            is_cam = 'carbamidomethyl' in mod_low
            if residues:
                aa, m = residues[-1]
                residues[-1] = (aa, m + extra)
                if is_cam:
                    explicit_cam[-1] = True
            else:
                pending += extra
                if is_cam:
                    pending_cam = True
            i = j + 1
        else:
            aa = seq[i]
            silac = SILAC_HEAVY.get(aa, 0.0) if is_heavy else 0.0
            residues.append((aa, AA_MONO.get(aa, 0.0) + pending + silac))
            explicit_cam.append(pending_cam)
            pending, pending_cam = 0.0, False
            i += 1
    if fixed_cam_c:
        cam_mass = MOD_MASS['Carbamidomethyl (C)']
        for idx, (aa, m) in enumerate(residues):
            if aa == 'C' and not explicit_cam[idx]:
                residues[idx] = (aa, m + cam_mass)
    return residues, unknown_mods


def to_skyline_modseq(modseq, fixed_cam_c=False):
    seq = modseq.strip('_')
    residues = []
    pending_tags, pending_cam, i = [], False, 0
    while i < len(seq):
        if seq[i] == '(':
            depth, j = 0, i
            while j < len(seq):
                if seq[j] == '(':
                    depth += 1
                elif seq[j] == ')':
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            mod_str = seq[i+1:j]
            mod_low = mod_str.lower()
            extra = next((v for k, v in MOD_MASS.items() if k.lower() == mod_low), None)
            if extra is None:
                extra = next((v for k, v in MOD_MASS.items() if mod_low in k.lower()), None)
            tag = f'[{extra:+.6f}]' if extra is not None else f'[{mod_str}]'
            is_cam = 'carbamidomethyl' in mod_low
            if residues:
                aa, tags, has_cam = residues[-1]
                tags.append(tag)
                residues[-1] = (aa, tags, has_cam or is_cam)
            else:
                pending_tags.append(tag)
                if is_cam:
                    pending_cam = True
            i = j + 1
        else:
            aa = seq[i]
            residues.append((aa, pending_tags, pending_cam))
            pending_tags, pending_cam = [], False
            i += 1
    if fixed_cam_c:
        cam_tag = f"[{MOD_MASS['Carbamidomethyl (C)']:+.6f}]"
        for idx, (aa, tags, has_cam) in enumerate(residues):
            if aa == 'C' and not has_cam:
                tags.append(cam_tag)
                residues[idx] = (aa, tags, True)
    return ''.join(aa + ''.join(tags) for aa, tags, _ in residues)


def precursor_mz(residues, charge):
    return (sum(m for _, m in residues) + H2O + charge * PROTON) / charge


def fragment_mz(residues, ion_type, position, charge=1, nl=0.0):
    mass = (sum(m for _, m in residues[:position]) if ion_type == 'b'
            else sum(m for _, m in residues[-position:]) + H2O)
    return (mass + nl + charge * PROTON) / charge


def read_summary_txt(msms_path):
    summary_path = os.path.join(os.path.dirname(os.path.abspath(msms_path)), 'summary.txt')
    if not os.path.isfile(summary_path):
        return None
    try:
        return pd.read_csv(summary_path, sep='\t', low_memory=False)
    except Exception:
        return None


def detect_fixed_cam_c(msms_path, msms, summ=None):
    if summ is not None and 'Fixed modifications' in summ.columns:
        vals = summ['Fixed modifications'].dropna().astype(str).tolist()
        return any('carbamidomethyl (c)' in v.lower() for v in vals)

    # Fallback: compare Cys-containing rows without explicit Carbamidomethyl tag
    sub = msms[
        msms['Sequence'].astype(str).str.contains('C', na=False)
        & ~msms['Modified sequence'].astype(str).str.contains('carbamidomethyl', case=False, na=False)
    ].head(50)
    if sub.empty:
        return False

    hits_cam, hits_nocam = 0, 0
    for _, row in sub.iterrows():
        try:
            z = int(row['Charge'])
            obs_neutral = float(row['m/z']) * z - z * PROTON
            modseq = str(row['Modified sequence'])
        except Exception:
            continue
        res_l_cam, _ = parse_modified_sequence(modseq, is_heavy=False, fixed_cam_c=True)
        res_h_cam, _ = parse_modified_sequence(modseq, is_heavy=True, fixed_cam_c=True)
        res_l_no, _ = parse_modified_sequence(modseq, is_heavy=False, fixed_cam_c=False)
        res_h_no, _ = parse_modified_sequence(modseq, is_heavy=True, fixed_cam_c=False)
        m_cam_l = sum(m for _, m in res_l_cam) + H2O
        m_cam_h = sum(m for _, m in res_h_cam) + H2O
        m_no_l = sum(m for _, m in res_l_no) + H2O
        m_no_h = sum(m for _, m in res_h_no) + H2O
        if min(abs(obs_neutral - m_cam_l), abs(obs_neutral - m_cam_h)) < 0.05:
            hits_cam += 1
        if min(abs(obs_neutral - m_no_l), abs(obs_neutral - m_no_h)) < 0.05:
            hits_nocam += 1
    return hits_cam > hits_nocam


NL_MASS = {
    '-H2O': -18.010565,
    '-NH3': -17.026549,
    '+H2O': 18.010565,
    '-H3PO4': -97.976896,
    '-HPO3': -79.966331,
}

ION_RE = re.compile(r'^([by])(\d+)(?:\((\d+)\+\))?$')


def parse_ion_label(label):
    s = label.strip()
    nl_tag, nl_mass = '', 0.0
    # Strip trailing neutral loss (e.g., y10-H2O or y10(2+)-H2O)
    for tag, delta in NL_MASS.items():
        if s.endswith(tag):
            nl_tag, nl_mass = tag, delta
            s = s[:-len(tag)]
            break
    # Also handle neutral loss before charge (e.g., y10-H2O(2+))
    m_chg = re.search(r'\((\d+)\+\)$', s)
    fcharge = None
    if m_chg:
        fcharge = int(m_chg.group(1))
        s = s[:m_chg.start()]
        if not nl_tag:
            for tag, delta in NL_MASS.items():
                if s.endswith(tag):
                    nl_tag, nl_mass = tag, delta
                    s = s[:-len(tag)]
                    break
    m = ION_RE.match(s)
    if not m:
        return None, None, None, '', 0.0
    if fcharge is None:
        fcharge = int(m.group(3)) if m.group(3) else 1
    return m.group(1), int(m.group(2)), fcharge, nl_tag, nl_mass


def format_ion_label(itype, pos, fcharge, nl_tag=''):
    chg_str = f'({fcharge}+)' if fcharge > 1 else ''
    return f'{itype}{pos}{chg_str}{nl_tag}'


def main(msms_path, scans_path, out_path, pep_thresh, top_n, min_score, fixed_cam='auto', skyline_out=None):
    msms = pd.read_csv(msms_path, sep='\t', low_memory=False)
    msms['msms_line'] = np.arange(2, len(msms) + 2)
    scans = pd.read_csv(scans_path, sep='\t', low_memory=False)
    scans['scan_line'] = np.arange(2, len(scans) + 2)
    print(f"msms: {len(msms):,} rows  |  scans: {len(scans):,} rows")

    summ = read_summary_txt(msms_path)
    if fixed_cam == 'auto':
        fixed_cam_c = detect_fixed_cam_c(msms_path, msms, summ=summ)
    else:
        fixed_cam_c = (fixed_cam == 'yes')
    print(f"Fixed Carbamidomethyl (C): {fixed_cam_c}")

    has_silac = False
    if 'Labeling state' in msms.columns and (msms['Labeling state'] == 1).any():
        has_silac = True
    elif summ is not None and 'Labels1' in summ.columns:
        lbl1_vals = ' '.join(summ['Labels1'].dropna().astype(str).tolist())
        if 'Arg10' in lbl1_vals or 'Lys8' in lbl1_vals:
            has_silac = True

    rt_msms_col  = next((c for c in ['Retention time', 'Retention time [min]', 'Retention time (min)'] if c in msms.columns), None)
    rt_scans_col = next((c for c in ['Precursor retention time', 'Retention time', 'Retention time [min]'] if c in scans.columns), None)
    ce_scans_col = next(
        (c for c in ['Average collision energy', 'Collision energy', 'CollisionEnergy'] if c in scans.columns),
        None,
    )
    print(f"RT columns → msms: {rt_msms_col}  |  scans: {rt_scans_col}  |  CE: {ce_scans_col}")

    rev_col  = next((c for c in ['Reverse', 'Decoy'] if c in msms.columns), None)
    cont_col = next((c for c in ['Contaminant', 'Potential contaminant'] if c in msms.columns), None)
    if rev_col:
        msms = msms[msms[rev_col].isna() | (msms[rev_col] != '+')]
    if cont_col:
        msms = msms[msms[cont_col].isna() | (msms[cont_col] != '+')]
    msms = msms[(msms['PEP'] <= pep_thresh) & (msms['Score'] >= min_score)]
    msms = msms[msms['Sequence'].notna() & (msms['Sequence'] != '')]
    print(f"After filtering: {len(msms):,} PSMs")

    # Drop charge-1 precursors with m/z > 700: tryptic peptides at those masses
    # are virtually never singly charged — these are MaxQuant mis-assignments
    bad_z1 = (msms['Charge'] == 1) & (msms['m/z'] > 700)
    if bad_z1.sum():
        print(f"Dropping {bad_z1.sum()} charge-1 mis-assigned precursors (m/z > 700)")
        msms = msms[~bad_z1]

    if msms.empty:
        print("WARNING: No PSMs remain after filtering — check thresholds.")
        return

    rename_map = {
        'Precursor ion mobility': 'Ion mobility (1/K0)',
        'Precursor ion mobility width': 'IM width',
    }
    if rt_scans_col:
        rename_map[rt_scans_col] = 'RT from scans'
    if ce_scans_col:
        rename_map[ce_scans_col] = 'Collision energy (eV)'
    if 'm/z' in scans.columns:
        rename_map['m/z'] = 'Scan m/z'

    scan_cols = ['Raw file', 'Scan number', *rename_map.keys(), 'scan_line']
    scans_im = scans[scan_cols].rename(columns=rename_map).copy()
    if 'RT from scans' not in scans_im.columns:
        scans_im['RT from scans'] = np.nan
    if 'Collision energy (eV)' not in scans_im.columns:
        scans_im['Collision energy (eV)'] = np.nan
    if 'Scan m/z' not in scans_im.columns:
        scans_im['Scan m/z'] = np.nan

    msms = msms.merge(scans_im, on=['Raw file', 'Scan number'], how='left')
    print(f"Ion mobility matched:     {msms['Ion mobility (1/K0)'].notna().sum():,} / {len(msms):,}")
    print(f"Collision energy matched: {msms['Collision energy (eV)'].notna().sum():,} / {len(msms):,}")

    # Determine true label (heavy/light) and theoretical Precursor m/z per PSM
    labels_out, theo_mzs, label_inferred, prec_mz_errs = [], [], [], []
    has_ls_col = 'Labeling state' in msms.columns
    for _, psm in msms.iterrows():
        modseq = str(psm['Modified sequence'])
        charge = int(psm['Charge'])
        res_l, _ = parse_modified_sequence(modseq, is_heavy=False, fixed_cam_c=fixed_cam_c)
        res_h, _ = parse_modified_sequence(modseq, is_heavy=True, fixed_cam_c=fixed_cam_c)
        has_kr = any(aa in SILAC_HEAVY for aa, _ in res_l)
        mz_l = precursor_mz(res_l, charge)
        mz_h = precursor_mz(res_h, charge)
        raw_ls = psm['Labeling state'] if has_ls_col else np.nan
        scan_mz = float(psm['Scan m/z']) if not pd.isna(psm['Scan m/z']) else np.nan

        if not pd.isna(raw_ls):
            lbl = 1 if (int(raw_ls) == 1 and has_kr) else 0
            inferred = False
        else:
            if has_silac and has_kr and not np.isnan(scan_mz):
                d_l = min(abs(scan_mz - (mz_l + iso * C13_DELTA / charge)) for iso in range(4))
                d_h = min(abs(scan_mz - (mz_h + iso * C13_DELTA / charge)) for iso in range(4))
                lbl = 1 if (d_h < d_l and d_h < 0.1) else 0
                inferred = True
            else:
                lbl = 0
                inferred = False

        theo_mz = mz_h if lbl == 1 else mz_l
        ref_mz = scan_mz if not np.isnan(scan_mz) else float(psm['m/z'])
        prec_err = min(abs(ref_mz - (theo_mz + iso * C13_DELTA / charge)) for iso in range(4))

        labels_out.append(lbl)
        theo_mzs.append(theo_mz)
        label_inferred.append(inferred)
        prec_mz_errs.append(prec_err)

    msms['_label'] = labels_out
    msms['_theo_mz'] = theo_mzs
    msms['_label_inferred'] = label_inferred
    msms['_prec_mz_err'] = prec_mz_errs

    n_inf = int(msms['_label_inferred'].sum())
    if n_inf:
        inf_h = int((msms['_label_inferred'] & (msms['_label'] == 1)).sum())
        inf_l = n_inf - inf_h
        print(f"Labels inferred from scan m/z: {n_inf:,} ({inf_h:,} heavy, {inf_l:,} light)")
    bad_prec = msms[msms['_prec_mz_err'] > 0.05]
    if len(bad_prec):
        print(f"WARNING: {len(bad_prec):,} PSMs have precursor m/z error > 0.05 Da")

    msms['_key'] = (
        msms['Modified sequence'].astype(str)
        + '|' + msms['Charge'].astype(str)
        + '|' + msms['_label'].astype(str)
    )
    best = msms.sort_values('Score', ascending=False).drop_duplicates('_key')
    print(f"Unique precursors: {len(best):,}")

    rows = []
    sky_rows = []
    for _, psm in best.iterrows():
        seq, modseq = str(psm['Sequence']), str(psm['Modified sequence'])
        charge = int(psm['Charge'])
        mz = float(psm['_theo_mz'])
        label = int(psm['_label'])
        score, pep_val = float(psm['Score']), float(psm['PEP'])
        im       = float(psm.get('Ion mobility (1/K0)', np.nan))
        im_width = float(psm.get('IM width', np.nan))
        ce       = float(psm.get('Collision energy (eV)', np.nan))
        scan_num = int(psm['Scan number']) if not pd.isna(psm.get('Scan number', np.nan)) else ''
        protein  = '' if pd.isna(psm.get('Proteins')) else str(psm['Proteins'])

        rt_val = psm.get(rt_msms_col, np.nan) if rt_msms_col else np.nan
        if pd.isna(rt_val):
            rt_val = psm.get('RT from scans', np.nan)
        try:
            rt = float(rt_val)
        except Exception:
            rt = np.nan

        matches_raw = str(psm.get('Matches', ''))
        intens_raw  = str(psm.get('Intensities', ''))
        masses_raw  = str(psm.get('Masses', ''))
        notes = []

        labels_list = [x.strip() for x in matches_raw.split(';') if x.strip()] if matches_raw not in ('', 'nan') else []
        if not labels_list:
            notes.append('Missing Matches')

        intens_list = []
        if intens_raw in ('', 'nan'):
            if labels_list:
                notes.append('Missing Intensities')
        else:
            for t in intens_raw.split(';'):
                try:
                    intens_list.append(float(t.strip()))
                except Exception:
                    intens_list.append(np.nan)
        if labels_list and not intens_list:
            notes.append('No valid intensities')
            intens_list = [np.nan] * len(labels_list)
        if len(labels_list) != len(intens_list):
            notes.append('Matches/Intensities length mismatch')

        masses_list = []
        if masses_raw not in ('', 'nan'):
            for t in masses_raw.split(';'):
                try:
                    masses_list.append(float(t.strip()))
                except Exception:
                    masses_list.append(np.nan)
        if masses_list and len(labels_list) != len(masses_list):
            notes.append('Matches/Masses length mismatch')

        residues, unknown_mods = parse_modified_sequence(
            modseq, is_heavy=(label == 1), fixed_cam_c=fixed_cam_c
        )

        ion_candidates = sorted(
            zip_longest(intens_list, labels_list, masses_list, fillvalue=np.nan),
            key=lambda x: (np.nan_to_num(x[0], nan=-1), x[1] if isinstance(x[1], str) else ''),
            reverse=True,
        )

        top_ions = []
        seen_ions = set()
        skipped_unverified = 0
        recharged = 0
        for inten, lbl, obs_m in ion_candidates:
            if not isinstance(lbl, str) or not lbl or lbl[0] not in ('y', 'b'):
                continue
            itype, pos, fcharge, nl_tag, nl_mass = parse_ion_label(lbl)
            if itype is None:
                continue
            calc = fragment_mz(residues, itype, pos, fcharge, nl_mass)
            if isinstance(obs_m, (int, float, np.floating)) and not np.isnan(obs_m):
                if abs(calc - obs_m) > 0.05:
                    best_cz, best_calc, best_err = None, None, float('inf')
                    for cz in range(1, charge + 1):
                        c2 = fragment_mz(residues, itype, pos, cz, nl_mass)
                        err = abs(c2 - obs_m)
                        if err < best_err:
                            best_cz, best_calc, best_err = cz, c2, err
                    if best_err <= 0.05:
                        fcharge, calc = best_cz, best_calc
                        recharged += 1
                    else:
                        skipped_unverified += 1
                        continue
            if fcharge >= charge:
                continue
            norm_lbl = format_ion_label(itype, pos, fcharge, nl_tag)
            if norm_lbl in seen_ions:
                continue
            seen_ions.add(norm_lbl)
            sky_frag = f'{itype}{pos}{nl_tag}'
            top_ions.append((norm_lbl, inten, calc, fcharge, sky_frag))
            if len(top_ions) == top_n:
                break

        if unknown_mods:
            notes.append(f"Unknown mod(s): {', '.join(sorted(set(unknown_mods)))}")
        if bool(psm['_label_inferred']):
            notes.append('Label inferred from scan m/z')
        if float(psm['_prec_mz_err']) > 0.05:
            notes.append(f"Precursor m/z diff {psm['_prec_mz_err']:.3f} Da")
        if recharged > 0:
            notes.append(f"{recharged} ion charge(s) resolved from Masses")
        if skipped_unverified > 0:
            notes.append(f"{skipped_unverified} unverified ion(s) skipped")
        if len(labels_list) > len(top_ions):
            notes.append(f'{len(top_ions)} y/b kept from {len(labels_list)} labels')

        sel = (f"score {score:.1f} PEP {pep_val:.2e} charge {charge} "
               f"label {'heavy' if label == 1 else 'light'} modseq {modseq} "
               f"msms_line {int(psm['msms_line'])} scan {scan_num}")

        sky_modseq = to_skyline_modseq(modseq, fixed_cam_c=fixed_cam_c) if skyline_out else None

        for norm_lbl, ion_intensity, calc_mz, fcharge, sky_frag in top_ions:
            rows.append({
                'Protein':               protein,
                'Peptide':               seq,
                'Modified sequence':     modseq,
                'Label':                 'heavy' if label == 1 else 'light',
                'Precursor charge':      charge,
                'Precursor m/z':         round(mz, 5),
                'RT (min)':              round(rt, 3) if not np.isnan(rt) else '',
                'Ion mobility (1/K0)':   round(im, 4) if not np.isnan(im) else '',
                'IM width':              round(im_width, 4) if not np.isnan(im_width) else '',
                'Collision energy (eV)': round(ce, 2) if not np.isnan(ce) else '',
                'Fragment ion':          norm_lbl,
                'Fragment m/z':          round(calc_mz, 5),
                'Fragment intensity':    round(ion_intensity, 1) if not np.isnan(ion_intensity) else '',
                'Score':                 score,
                'PEP':                   f'{pep_val:.2e}',
                'msms_line':             int(psm['msms_line']),
                'scan_line':             int(psm['scan_line']) if not pd.isna(psm.get('scan_line', np.nan)) else '',
                'Selection note':        sel,
                'Transition note':       '; '.join(notes),
            })
            if skyline_out:
                sky_rows.append({
                    'Protein Name':                protein,
                    'Peptide Modified Sequence':   sky_modseq,
                    'Label Type':                  'heavy' if label == 1 else 'light',
                    'Precursor Charge':            charge,
                    'Precursor m/z':               round(mz, 5),
                    'Product Charge':              fcharge,
                    'Product m/z':                 round(calc_mz, 5),
                    'Fragment Name':               sky_frag,
                    'Explicit Retention Time':     round(rt, 3) if not np.isnan(rt) else '',
                    'Explicit Collision Energy':   round(ce, 2) if not np.isnan(ce) else '',
                    'Explicit Ion Mobility':       round(im, 4) if not np.isnan(im) else '',
                    'Explicit Ion Mobility Units': '1/K0' if not np.isnan(im) else '',
                    'Library Intensity':           round(ion_intensity, 1) if not np.isnan(ion_intensity) else '',
                })

    if not rows:
        print("WARNING: No transitions generated — check thresholds.")
        return

    out = pd.DataFrame(rows)
    out['_lo'] = out['Label'].map({'light': 0, 'heavy': 1})
    out = out.sort_values(['Protein', 'Peptide', 'Modified sequence', '_lo', 'Precursor charge', 'Fragment ion'])
    sort_order = out.index
    out = out.drop(columns='_lo').reset_index(drop=True)
    out.to_csv(out_path, sep='\t', index=False)

    print(f"\nWritten: {out_path}")
    print(f"  Transitions:       {len(out):,}")
    print(f"  Unique precursors: {out[['Modified sequence','Precursor charge','Label']].drop_duplicates().shape[0]}")
    print(f"  Unique peptides:   {out['Peptide'].nunique()}")
    print(f"  With IM:           {(out['Ion mobility (1/K0)'] != '').sum():,}")
    print(f"  With CE:           {(out['Collision energy (eV)'] != '').sum():,}")
    missing_rt = (out['RT (min)'] == '').sum()
    if missing_rt:
        print(f"  Missing RT:        {missing_rt:,}")
    noted = (out['Transition note'] != '').sum()
    if noted:
        print(f"  Transition notes:  {noted:,}")

    if skyline_out:
        sky_df = pd.DataFrame(sky_rows).loc[sort_order].reset_index(drop=True)
        sky_df.to_csv(skyline_out, index=False)
        print(f"Written Skyline CSV: {skyline_out} ({len(sky_df):,} transitions)")


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--msms',        required=True)
    ap.add_argument('--scans',       required=True)
    ap.add_argument('--out',         default='prm_transitions.tsv')
    ap.add_argument('--skyline_out', default=None)
    ap.add_argument('--pep',         type=float, default=0.01)
    ap.add_argument('--top_n',       type=int,   default=5)
    ap.add_argument('--min_score',   type=float, default=40.0)
    ap.add_argument('--fixed_cam',   choices=['auto', 'yes', 'no'], default='auto')
    args = ap.parse_args()
    main(args.msms, args.scans, args.out, args.pep, args.top_n, args.min_score, args.fixed_cam, args.skyline_out)
