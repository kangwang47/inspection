"""V35 exact comparison, NG tool attribution, persistent GRAY and manual overrides.
No PySide6 or Tkinter imports; independently testable."""
import json,os,re,shutil
from pathlib import Path
try:
    from .vision_core import CAP, is_aggregate_judgement_tool
except ImportError:
    from vision_core import CAP, is_aggregate_judgement_tool

ORDER={'GRAY':0,'搬送汚れ':1,'NG':2,'OK':3,'未判定':4}
def category(s):
    if s.get('manual')=='GRAY' or s.get('auto_gray'):return 'GRAY'
    if s.get('transport_dirt') or s.get('manual')=='搬送汚れ':return '搬送汚れ'
    if s.get('manual')=='NG':return 'NG'
    if s.get('manual')=='OK':return 'OK'
    return '未判定'

class ReviewEngine:
    def __init__(self,name,l1,l2,memory_root=None):
        self.name=name;self.l1=l1;self.l2=l2;self.memory_root=Path(memory_root or Path(__file__).resolve().parent)
        self.samples=[];self.manual_overrides={};self.stats={};self.gray_folder='';self.gray_positions=set()
        self._load_gray_memory()
    def reset(self):
        self.samples=[];self.stats={};self.calc()

    def _sample_key(self, x, y):
        """用两侧原始时间戳组成的身份标识：只要没有重新读取CSV，重跑“生成对照”、
            调整空白/反转甚至清空重建，都不会变，用来让人工判定（尤其GRAY）持久生效。"""
        if not x or not y:
            return None
        return (x['old']['ts'], y['old']['ts'])

    def _gray_memory_path(self):
        safe_name = re.sub('[^0-9A-Za-z_\\-]+', '_', self.name) or 'group'
        return self.memory_root / f'gray_memory_{safe_name}.json'

    def _load_gray_memory(self):
        self.gray_positions = set()
        self.gray_folder = ''
        try:
            path = self._gray_memory_path()
            if path.is_file():
                data = json.loads(path.read_text(encoding='utf-8-sig'))
                self.gray_positions = {int(x) for x in data.get('positions', []) if 1 <= int(x) <= CAP}
                self.gray_folder = data.get('folder', '') or ''
        except Exception:
            pass

    def _save_gray_memory(self):
        try:
            data = {'positions': sorted(self.gray_positions), 'folder': self.gray_folder or ''}
            self._gray_memory_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass

    def _copy_gray_photos(self, sample):
        """把这条GRAY样本设备1/设备2最多8张照片复制进GRAY文件夹，文件名带位置号方便识别；
            同名文件已存在则跳过，不会重复占用磁盘。"""
        if not self.gray_folder:
            return
        try:
            dest = Path(self.gray_folder)
            dest.mkdir(parents=True, exist_ok=True)
        except Exception:
            return
        no = sample.get('no')
        for dev_label, item in (('D1', sample.get('x')), ('D2', sample.get('y'))):
            if not item:
                continue
            for idx, path in sorted((item.get('pics') or {}).items()):
                if not path or not os.path.isfile(path):
                    continue
                try:
                    target = dest / f'{no:03d}_{dev_label}_{idx}_{Path(path).name}'
                    if not target.exists():
                        shutil.copy2(path, target)
                except Exception:
                    pass

    def run(self):
        a, b = (self.l1.build(), self.l2.build())
        self.samples = []
        for i, (x, y) in enumerate(zip(a, b), 1):
            j1 = x['new']['result'] if x else ''
            j2 = y['new']['result'] if y else ''
            valid = x is not None and y is not None and (j1 in ('OK', 'NG')) and (j2 in ('OK', 'NG'))
            pics1 = x.get('pics', {}) if x else {}
            pics2 = y.get('pics', {}) if y else {}
            missing_side = valid and (len(pics1) == 0 or len(pics2) == 0)
            if valid and len(pics1) == 0 and (len(pics2) == 0):
                auto_reason = 'BOTH_NO_PHOTO'
            elif valid and len(pics1) == 0:
                auto_reason = 'D1_NO_PHOTO'
            elif valid and len(pics2) == 0:
                auto_reason = 'D2_NO_PHOTO'
            else:
                auto_reason = ''
            transport_dirt = valid and j1 == 'OK' and (j2 == 'NG')
            initial_manual = '搬送汚れ' if transport_dirt else 'GRAY' if missing_side else ''
            manual_value = initial_manual
            excluded = transport_dirt
            auto_gray_display = missing_side
            auto_reason_display = auto_reason
            came_from_memory = False
            if valid:
                override = self.manual_overrides.get(self._sample_key(x, y))
                if override:
                    manual_value = override
                    excluded = False
                    transport_dirt = False
                    if override != 'GRAY':
                        auto_gray_display = False
                        auto_reason_display = ''
                    else:
                        came_from_memory = True
                elif i in self.gray_positions:
                    manual_value = 'GRAY'
                    excluded = False
                    transport_dirt = False
                    auto_gray_display = False
                    auto_reason_display = ''
                    came_from_memory = True
            sample = {'no': i, 'x': x, 'y': y, 'j1': j1, 'j2': j2, 'valid': valid, 'same': valid and j1 == j2, 'manual': manual_value, 'auto_gray': auto_gray_display, 'auto_gray_reason': auto_reason_display, 'transport_dirt': transport_dirt, 'excluded': excluded}
            self.samples.append(sample)
            if came_from_memory and manual_value == 'GRAY':
                self._copy_gray_photos(sample)
        self.calc()

    def _original_image_number_maps(self):
        """通过对象身份建立原始图片号映射，不使用已插空/反转后的最终位置。"""
        d1 = {id(item): index + 1 for index, item in enumerate(self.l1.items)}
        d2 = {id(item): index + 1 for index, item in enumerate(self.l2.items)}
        return (d1, d2)

    def ng_tool_positions(self):
        """Collect actual CSV tool failures by device and comparison position."""
        devices = {}
        for side in ('x', 'y'):
            by_tool = {}
            for sample in self.samples:
                item = sample.get(side)
                if not item:
                    continue
                for tool in item['new'].get('tools', []):
                    if tool and not is_aggregate_judgement_tool(tool):
                        by_tool.setdefault(tool, set()).add(sample['no'])
            devices[side] = by_tool
        return devices

    def collect_ng_tool_statistics(self):
        """统计NGツール，并保留各工具对应的旧CSV原始图片号。
            同时把“不一致”样本里触发NG的一侧的工具，镜像标注到另一侧对应的原始图片号上
            （另一侧本身没有报这个工具的NG，但同一物理位置的照片值得对照复核）。"""
        base_samples = [s for s in self.samples if s.get('valid') and (not s.get('excluded', False))]
        nongray_samples = [s for s in base_samples if s.get('manual') != 'GRAY']
        d1_numbers, d2_numbers = self._original_image_number_maps()

        def collect_raw(samples, side, number_map):
            result = {}
            for sample in samples:
                item = sample.get(side)
                if not item:
                    continue
                original_no = number_map.get(id(item))
                if original_no is None:
                    continue
                mismatch = not sample.get('same', True)
                for name in set(item.get('new', {}).get('tools', []) or []):
                    name = str(name).strip()
                    if not name or is_aggregate_judgement_tool(name):
                        continue
                    entry = result.setdefault(name, {'count': 0, 'numbers': set(), 'mismatch_numbers': set(), 'mirror_numbers': set()})
                    entry['count'] += 1
                    entry['numbers'].add(original_no)
                    if mismatch:
                        entry['mismatch_numbers'].add(original_no)
            return result

        def mirror(samples, src_side, dst_side, dst_number_map, dst_result):
            """按不一致结果把src_side（触发NG的一侧）的工具名，反过来登记到dst_side
                对应的原始图片号下——不计入dst的NGサンプル数/占比，只让照片和"不一致数"可见，
                方便直接翻到另一台设备当时的照片去核对/修改。"""
            for sample in samples:
                if sample.get('same', True):
                    continue
                src_item = sample.get(src_side)
                dst_item = sample.get(dst_side)
                if not src_item or not dst_item:
                    continue
                dst_no = dst_number_map.get(id(dst_item))
                if dst_no is None:
                    continue
                for name in set(src_item.get('new', {}).get('tools', []) or []):
                    name = str(name).strip()
                    if not name:
                        continue
                    entry = dst_result.setdefault(name, {'count': 0, 'numbers': set(), 'mismatch_numbers': set(), 'mirror_numbers': set()})
                    entry['numbers'].add(dst_no)
                    entry['mismatch_numbers'].add(dst_no)
                    entry['mirror_numbers'].add(dst_no)

        def finalize(result):
            for entry in result.values():
                entry['numbers'] = sorted(entry['numbers'])
                entry['mismatch_numbers'] = sorted(entry['mismatch_numbers'])
                entry['mirror_numbers'] = sorted(entry['mirror_numbers'])
            return result
        d1_base = collect_raw(base_samples, 'x', d1_numbers)
        d2_base = collect_raw(base_samples, 'y', d2_numbers)
        d1_nongray = collect_raw(nongray_samples, 'x', d1_numbers)
        d2_nongray = collect_raw(nongray_samples, 'y', d2_numbers)
        mirror(base_samples, 'x', 'y', d2_numbers, d2_base)
        mirror(base_samples, 'y', 'x', d1_numbers, d1_base)
        mirror(nongray_samples, 'x', 'y', d2_numbers, d2_nongray)
        mirror(nongray_samples, 'y', 'x', d1_numbers, d1_nongray)
        for result in (d1_base, d2_base, d1_nongray, d2_nongray):
            finalize(result)
        return {'base_total': len(base_samples), 'nongray_total': len(nongray_samples), 'd1_base': d1_base, 'd2_base': d2_base, 'd1_nongray': d1_nongray, 'd2_nongray': d2_nongray}

    def calc(self):
        base=[s for s in self.samples if s['valid'] and not s.get('excluded',False)]
        same=sum(bool(s['same']) for s in base)
        final=[s for s in base if s['manual']!='GRAY']
        self.stats={'valid':len(base),'same':same,'gray_valid':len(final),
                    'gray_same':sum(bool(s['same']) for s in final),
                    'excluded':sum(bool(s.get('excluded',False)) for s in self.samples),
                    'gray_count':len(base)-len(final)}
        return self.stats

    def manual(self,positions,value):
        # V35 fast_manual behavior including persistence by old timestamps.
        changed=[]
        for no in positions:
            if not 1<=int(no)<=len(self.samples):continue
            sample=self.samples[int(no)-1]
            if not sample.get('valid'):continue
            sample['manual']=value
            if value in ('OK','NG','GRAY'):
                sample['transport_dirt']=False;sample['excluded']=False
                if value!='GRAY':sample['auto_gray']=False;sample['auto_gray_reason']=''
                key=self._sample_key(sample.get('x'),sample.get('y'))
                if key is not None:self.manual_overrides[key]=value
                if value=='GRAY':
                    if no not in self.gray_positions:self.gray_positions.add(no);self._save_gray_memory()
                    self._copy_gray_photos(sample)
                elif no in self.gray_positions:
                    self.gray_positions.discard(no);self._save_gray_memory()
            changed.append(int(no))
        self.calc();return changed

    def ordered_positions(self,by_category=False):
        if by_category:return [s['no'] for s in sorted(self.samples,key=lambda s:(ORDER.get(category(s),9),s['no']))]
        return [s['no'] for s in self.samples]

    def override_payload(self):
        return [{'device1_timestamp':a,'device2_timestamp':b,'value':value}
                for (a,b),value in self.manual_overrides.items()]

    def load_overrides(self,entries):
        self.manual_overrides={(str(e['device1_timestamp']),str(e['device2_timestamp'])):str(e['value'])
                               for e in entries if e.get('device1_timestamp') and e.get('device2_timestamp')}
