"""Opt-in rule timing and OS counters; intervals are wall time. MIT."""
import argparse
from collections import defaultdict, deque
import csv
from functools import cache
import gzip
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def group(kind, command):
    text = ' '.join(command)
    if kind == 'compile':
        if re.search(r'CMakeFiles/(?:heartgold|platinum)_overlay_\d+\.dir/', text):
            return 'Native overlay object compilation'
        if re.search(r'CMakeFiles/(?:heartgold|platinum)_main\.dir/', text):
            return 'Native game object compilation'
        if 'guest32-lower.dir' in text or 'guest32-codegen.dir' in text:
            return 'LLVM tool compilation'
        if 'test_' in text:
            return 'Test object compilation'
        return 'SDK and host object compilation'
    if kind == 'link':
        if 'cmake_link_script' in command:
            index = command.index('cmake_link_script') + 1
            text += ' ' + Path(command[index]).read_text()
        if re.search(r'(?:heartgold|platinum)_image_', text):
            return 'Native image linking'
        if 'ar ' in text or 'ranlib ' in text or '.a ' in text:
            return 'Static archive creation'
        return 'Executable and library linking'
    script = next((Path(x).name for x in command if x.endswith('.py')), None)
    task = command[command.index('--task') + 1] if '--task' in command else None
    if script in ('asset_manifest.py', 'closure.py') and task in ('plan', 'catalogue'):
        return 'Original asset generation'
    if script == 'semantic_slots.py' or (script == 'closure.py' and task in ('semantic_slots', 'semantic_report')):
        return 'ABI census and approval publication'
    if script in ('closure.py', 'admission.py') or 'provider-closure170' in text:
        return 'Provider closure pipeline'
    if 'native_overlay_link.py' in text:
        return 'Native overlay linking and validation'
    if 'guest32' in text:
        return 'Guest image compilation and admission'
    if any(x in text for x in ('assets/', 'asset-plans/', 'hg_asset_compiler', 'nitroarc', 'jsonproc', 'msgenc', 'gfx', 'generated/')):
        return 'Original asset generation'
    # Keep uncommon commands identifiable rather than hiding them in a bucket.
    return 'Generated sources/checks: ' + (script or Path(command[0]).name)


def launch(kind, command):
    directory = os.environ.get('HEARTGOLD_COMMAND_TRACE')
    if not directory:
        os.execvp(command[0], command)
    path = Path(directory);path.mkdir(parents=True,exist_ok=True)
    actual, resources = resources_instrument(command, path / f"{os.getpid()}.resources.txt")
    start_ns = time.monotonic_ns();start=start_ns/1e9
    status = 127
    try:
        status = subprocess.call(actual)
        return status if status >= 0 else 128 - status
    finally:
        end_ns = time.monotonic_ns();end=end_ns/1e9
        (path / (str(os.getpid()) + '.json')).write_text(json.dumps(dict(
            start=start, end=end,start_ns=start_ns,end_ns=end_ns,elapsed_ns=end_ns-start_ns,
            resources=resources_read(resources), group=group(kind, command), kind=kind,
            command=command, directory=os.getcwd(), status=status)) + '\n')


def distribution(records, start, end):
    """Partition wall time by the exact set of concurrently active work groups.

    No arbitrary assignment of overlapping work to one category. Detailed
    command totals are separately reported as process-seconds and not added
    to this partition. Gaps are explicitly orchestration/uninstrumented time.
    """
    events = {}
    for row in records:
        lo, hi = max(start, row['start']), min(end, row['end'])
        if hi <= lo:
            continue
        events.setdefault(lo, []).append((row['group'], 1))
        events.setdefault(hi, []).append((row['group'], -1))
    active, totals, previous = {}, {}, start
    for point in sorted({start, end, *events}):
        label = ' + '.join(sorted(k for k, count in active.items() if count))
        label = label or 'Make scheduling/dependency scans and uninstrumented rule overhead'
        totals[label] = totals.get(label, 0.0) + point - previous
        for name, delta in events.get(point, []):
            active[name] = active.get(name, 0) + delta
        previous = point
    return dict(sorted(((k, v) for k, v in totals.items() if v > 0),
                       key=lambda item: -item[1]))


def report(directory, start, end):
    directory = Path(directory)
    records = [json.loads(p.read_text()) for p in directory.glob('*.json')
               if p.name != 'summary.json']
    process = {}
    for row in records:
        process[row['group']] = process.get(row['group'], 0) + row['end'] - row['start']
    summary = dict(wall_seconds=end-start,
        wall_partition=distribution(records, start, end),
        overlapping_command_seconds=process, commands=len(records),
        caveat='Opt-in Python/time launchers add overhead; nanosecond timestamps do not imply nanosecond measurement accuracy; gaps include launcher startup and scheduler internals. '
               'Provider/ABI nested phases remain in their dedicated profiles.')
    (directory / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    return summary


def trace_records(root):
    def read(directory):
        return [dict(json.loads(p.read_bytes()), record=p.name)
                for p in sorted((root / directory).glob('*.json')) if p.name != 'summary.json']

    children = read('subprocesses')
    by_parent = defaultdict(list)
    for child in children:
        by_parent[child['parent_pid']].append(child)
    return read('rules'), children, by_parent


def observed_seconds(parent, rows):
    return union((max(parent['start'], row['start']), min(parent['end'], row['end'])) for row in rows)


def union(intervals):
    total=0.;end=float('-inf')
    for lo,hi in sorted(intervals):
        if hi>lo:
            total+=max(0.,hi-max(lo,end));end=max(end,hi)
    return total


def inventory_snapshot(build,trace):
    """Freeze the graph and log before CTest can modify canonical artifacts."""
    build=Path(build);out=Path(trace)/'inventory-inputs';out.mkdir(exist_ok=True)
    result=subprocess.run(['ninja','-C',str(build),'-t','compdb'],text=True,capture_output=True,check=True)
    (out/'graph.json').write_text(result.stdout)
    shutil.copyfile(build/'.ninja_log',out/'ninja.log')
    if (build/'logs/bootstrap.log').exists():shutil.copyfile(build/'logs/bootstrap.log',out/'bootstrap.log')
    profiles={}
    for pattern in ('asset-plans/*-profile.json','semantic-slots/*profile.json',
                    'provider-closure170/*profile.json','provider-compilation/*report.json',
                    'semantic-slots/frontend-batch/*report.json',
                    '*-source-batch/*profile.json','native-overlays/*profile.json'):
        for path in sorted(build.glob(pattern)):
            profiles[str(path.relative_to(build))]=json.loads(path.read_text())
    (out/'component-profiles.json').write_text(json.dumps(profiles,indent=2)+'\n')


def inventory_operation(command):
    if not command:return 'empty command','unclassified'
    name=Path(command[0]).name
    if name=='time' or any(Path(x).name=='trace_build.py' for x in command):
        return name+' instrumentation wrapper','instrumentation'
    scripts=[Path(x).name for x in command if x.endswith('.py')]
    if scripts:
        script=scripts[0]
        position=next(i for i,x in enumerate(command) if Path(x).name==script)
        mode=command[position+1] if position+1<len(command) and command[position+1] in ('launch','ensure') else ''
        return script+(' '+mode if mode else ''),'orchestration/generation/validation'
    if name in ('clang','clang++','cc','c++') or name.startswith('clang-'):
        if '-emit-llvm' in command:return name+' frontend IR','compiler'
        if '-c' in command:return name+' object compilation','compiler'
        return name+' link/driver','linker'
    if name in ('guest32-lower','guest32-codegen','native-object-launcher'):
        mode=next((x for x in command[1:] if x.startswith('--')), 'backend')
        return name+' '+mode,('orchestration/generation/validation' if name=='native-object-launcher' else 'compiler/analysis')
    if name in ('ar','llvm-ar','ranlib','llvm-ranlib'):return name,'archive'
    if name in ('nm','llvm-nm','otool','dyld_info','lipo','xcrun'):return name,'inspection/tool startup'
    if name=='hg_asset_compiler':return name,'asset compiler'
    return name,'other tool (inspect command)'


def inventory_band(seconds):
    if seconds<=.01:return '<=10 ms'
    if seconds<=.1:return '10–100 ms'
    if seconds<=1:return '100–1000 ms'
    if seconds<=5:return '1–5 seconds'
    return '>5 seconds'


def inventory_profile_metrics(profiles):
    result=[]
    def visit(source,value,path=()):
        if isinstance(value,dict):
            if 'start_ns' in value and 'end_ns' in value:
                seconds=(value['end_ns']-value['start_ns'])/1e9
                result.append(dict(source=source,path='/'.join((*path,'event_seconds')),seconds=seconds,band=inventory_band(seconds)))
            for key,item in value.items():
                if isinstance(item,(int,float)) and not isinstance(item,bool) and (key=='seconds' or key.endswith('_seconds') or (path and path[-1]=='phases')):
                    result.append(dict(source=source,path='/'.join((*path,key)),seconds=item,band=inventory_band(item)))
                else:visit(source,item,(*path,key))
        elif isinstance(value,list):
            for index,item in enumerate(value):visit(source,item,(*path,str(index)))
    for source,profile in profiles.items():visit(source,profile)
    return result


def inventory_configure_inventory(trace):
    trace=Path(trace)
    source=trace/'configure.json'
    compressed=trace/'configure.json.gz'
    if not source.exists() and not compressed.exists():return None
    with (source.open() if source.exists() else gzip.open(compressed,'rt')) as f:
        events=json.load(f)
    stacks=defaultdict(list);groups={};count=0;unmatched=0
    fields=['name','location','arguments','inclusive_seconds','outside_nested_commands_seconds']
    with gzip.open(trace/'inventory-configure.csv.gz','wt',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for event in events:
            key=(event.get('pid'),event.get('tid'))
            if event['ph']=='B':stacks[key].append([event,0.])
            elif event['ph']=='E':
                if not stacks[key]:unmatched+=1;continue
                begin,child=stacks[key].pop();seconds=(event['ts']-begin['ts'])/1e6
                outside=max(0.,seconds-child)
                if stacks[key]:stacks[key][-1][1]+=seconds
                args=begin.get('args',{});name=begin.get('name','unknown');location=args.get('location','native CMake scope')
                writer.writerow(dict(name=name,location=location,arguments=args.get('functionArgs',''),inclusive_seconds=seconds,outside_nested_commands_seconds=outside))
                group=groups.setdefault((name,location),dict(name=name,location=location,count=0,inclusive_seconds=0.,outside_nested_commands_seconds=0.,max_seconds=0.))
                group['count']+=1;group['inclusive_seconds']+=seconds;group['outside_nested_commands_seconds']+=outside;group['max_seconds']=max(group['max_seconds'],seconds)
                count+=1
    result=dict(commands=count,unmatched_events=unmatched+sum(len(s) for s in stacks.values()),
        groups=sorted(groups.values(),key=lambda x:-x['outside_nested_commands_seconds']),
        caveat='CMake commands/scopes only. Outside nested commands includes native work and waits, not CPU attribution; inclusive scopes overlap.')
    (trace/'inventory-configure-summary.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def inventory_generate(trace, bootstrap_seconds=None, *, summarize=False):
    trace=Path(trace)
    if bootstrap_seconds is None:
        prior=trace/'inventory.json'
        bootstrap_seconds=json.loads(prior.read_text()).get('bootstrap_seconds',0) if prior.exists() else 0
    stages=json.loads((trace/'stages.json').read_text())
    records = trace_records(trace)
    if summarize:
        session_report(trace, stages, records)
    rules, children, by_parent = records
    ledger = []
    for kind,rows in [('rule',rules),('child',children)]:
        for row in rows:
            op,category=inventory_operation(row['command']);wall=row['end']-row['start']
            direct=by_parent.get(row.get('pid'),[]) if kind=='child' else []
            observed = observed_seconds(row, direct)
            ledger.append(dict(kind=kind,record=row['record'],phase=row.get('phase','Native build'),
                operation=op,category=category,seconds=wall,band=inventory_band(wall),
                outside_observed_children_seconds=max(0.,wall-observed) if kind=='child' else None,
                command=row['command'],status=row.get('status'),start=row['start'],end=row['end']))
    groups=defaultdict(list)
    for row in ledger:groups[(row['kind'],row['phase'],row['operation'],row['category'])].append(row)
    summaries=[]
    for (kind,phase,op,category),rows in groups.items():
        times=sorted(x['seconds'] for x in rows)
        summaries.append(dict(kind=kind,phase=phase,operation=op,category=category,count=len(rows),
            summed_seconds=sum(times),median_seconds=statistics.median(times),max_seconds=max(times),
            p95_seconds=times[min(len(times)-1,int(.95*len(times)))],
            outside_children_sum_seconds=sum(x['outside_observed_children_seconds'] or 0 for x in rows),
            bands={b:sum(x['band']==b for x in rows) for b in map(inventory_band,(0,.02,.2,2,6))},
            example_command=rows[0]['command']))
    summaries.sort(key=lambda x:-x['summed_seconds'])
    stage_coverage=[]
    for stage in stages:
        start,end=stage['start'],stage['end']
        observed=[x for x in rules if x['end']>start and x['start']<end] if stage['name']=='Native build' else [x for x in children if x.get('phase')==stage['name']]
        active = observed_seconds(stage, observed)
        stage_coverage.append(dict(name=stage['name'],seconds=end-start,observed_union_seconds=active,
            outside_observed_seconds=max(0.,end-start-active),records=len(observed)))
    inputs=trace/'inventory-inputs';graph=json.loads((inputs/'graph.json').read_text())
    def normalize(output):
        root=Path(graph[0]['directory']) if graph else Path('.')
        p=Path(output)
        return str(p.relative_to(root)) if p.is_absolute() and p.is_relative_to(root) else str(p)
    actions={}
    for line in (inputs/'ninja.log').read_text().splitlines():
        if line.startswith('#'):continue
        fields=line.split('\t')
        if len(fields)!=5:raise ValueError('Unexpected Ninja log record')
        lo,hi,mtime,output,signature=fields
        actions.setdefault((int(lo),int(hi),signature),[]).append(normalize(output))
    output_actions={output:key for key,outputs in actions.items() for output in outputs}
    graph_ledger=[];matched=set()
    for edge in graph:
        key=output_actions.get(normalize(edge['output']))
        if key:matched.add(key)
        graph_ledger.append(dict(edge,observed=key is not None,
            ninja_seconds=(key[1]-key[0])/1000 if key else None,
            status='executed (log snapshot)' if key else 'not executed / phony / outside default target'))
    unmatched=[dict(start_ms=key[0],end_ms=key[1],seconds=(key[1]-key[0])/1000,outputs=outputs)
               for key,outputs in actions.items() if key not in matched]
    graph_coverage=dict(declared_edges=len(graph),declared_command_edges=sum(bool(x['command']) for x in graph),
        ninja_logged_actions=len(actions),mapped_actions=len(matched),unmapped_actions=unmatched,
        matched_percent=100*len(matched)/len(actions) if actions else 100)
    tests=[]
    if (trace/'tests.xml').exists():
        xml=ET.parse(trace/'tests.xml')
        tests=[dict(name=x.attrib['name'],seconds=float(x.attrib.get('time',0)),
                    status=x.attrib.get('status', ''),
                    failed=x.find('failure') is not None or x.find('error') is not None)
               for x in xml.iter('testcase')]
    envelope_start=min(x['start'] for x in stages);envelope_end=max(x['end'] for x in stages)
    envelope_gap=envelope_end-envelope_start-union((x['start'],x['end']) for x in stages)
    configure=inventory_configure_inventory(trace)
    profile_path=inputs/'component-profiles.json'
    metrics=inventory_profile_metrics(json.loads(profile_path.read_text()) if profile_path.exists() else {})
    with (trace/'inventory-profile-metrics.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['source','path','seconds','band']);writer.writeheader();writer.writerows(metrics)
    result=dict(configure=configure,profile_metrics=metrics,scope='All recorded stages, all declared Ninja edges, every logged action, every traced rule and Python child, all CTest cases. Opaque internal work remains explicitly identified.',
        graph_coverage=graph_coverage,stages=stage_coverage,bootstrap_seconds=bootstrap_seconds,
        between_stages_seconds=envelope_gap,wall_envelope_seconds=envelope_end-envelope_start,
        ledger=ledger,operations=summaries,graph=graph_ledger,tests=tests,
        limitations=['Snapshot covers Native build and configure log actions; CTest mutations occur afterward.',
          'Nested/inclusive process seconds are not additive savings or critical-path time.',
          'Outside observed children is parent work, I/O, waits and opaque native descendants, not Python CPU time.',
          '100% ledger accounting is not instruction-level coverage. Native compiler internals and scheduler gaps remain opaque.',
          'Bootstrap duration has one-second shell precision; bootstrap subprocesses are not individually traced.',
          'Unexecuted graph edges have no runtime claim. Runtime diagnostics require cartridge configuration.'])
    (trace/'inventory.json').write_text(json.dumps(result,indent=2)+'\n')
    with (trace/'inventory.csv').open('w',newline='') as f:
        fields=['kind','record','phase','operation','category','seconds','band','outside_observed_children_seconds','status','command']
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader()
        for row in ledger:writer.writerow(dict(row,command=shlex.join(row['command'])))
    lines=['# Complete build work inventory','',result['scope'],'',
        '## Coverage','',f"Ninja actions mapped to graph edges: {len(matched)}/{len(actions)} ({graph_coverage['matched_percent']:.2f}%).",
        f"Declared edges: {len(graph)}; trace rule records: {len(rules)}; child records: {len(children)}; CTest cases: {len(tests)}.",
        f'Bootstrap: {bootstrap_seconds:.3f} s; between-stage runner/reporting work: {envelope_gap:.3f} s.','',
        '| Stage | Wall seconds | Observed interval union | Outside observed intervals |','| --- | ---: | ---: | ---: |']
    lines += [f"| {x['name']} | {x['seconds']:.3f} | {x['observed_union_seconds']:.3f} | {x['outside_observed_seconds']:.3f} |" for x in stage_coverage]
    if unmatched:
        lines+=['','Unmapped actions (retained, never silently dropped):','']+[f"- {x['seconds']:.3f} s: {', '.join(x['outputs'])}" for x in unmatched]
    lines+=['','## All observed operation families','',
        'Inclusive rows overlap. Band is based on each invocation, not the sum. Every individual command is in inventory.csv; every declared edge is in inventory.json.','',
        '| Layer / stage | Operation | Kind | Calls | Sum seconds | Median ms | Max ms | Calls >100 ms |',
        '| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |']
    lines += [f"| {x['kind']} / {x['phase']} | {x['operation']} | {x['category']} | {x['count']} | {x['summed_seconds']:.3f} | {1000*x['median_seconds']:.1f} | {1000*x['max_seconds']:.1f} | {sum(v for k,v in x['bands'].items() if k not in ('<=10 ms','10–100 ms'))} |" for x in summaries]
    lines+=['','## Internal component timing metrics','',f'{len(metrics)} durations retained in inventory-profile-metrics.csv, including per-member preparation, receipts and publication. Metrics overlap; CPU seconds are not wall seconds.','', '| Profile | Metric | Seconds |','| --- | --- | ---: |']
    lines += [f"| {x['source']} | {x['path']} | {x['seconds']:.3f} |" for x in sorted(metrics,key=lambda x:-x['seconds']) if x['seconds']>=1 and not any(part.isdigit() for part in x['path'].split('/'))]
    if configure:
        lines+=['','## CMake configure commands','',f"{configure['commands']} commands/scopes recorded; {configure['unmatched_events']} unmatched events. Full ledger: inventory-configure.csv.gz.",'', '| Command | Location | Calls | Outside nested commands, seconds | Max inclusive seconds |','| --- | --- | ---: | ---: | ---: |']
        lines += [f"| {x['name']} | {x['location']} | {x['count']} | {x['outside_nested_commands_seconds']:.3f} | {x['max_seconds']:.3f} |" for x in configure['groups'][:30]]
    lines+=['','## Limits','']+['- '+x for x in result['limitations']]
    (trace/'inventory.md').write_text('\n'.join(lines)+'\n')
    return result

def inventory_main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('trace',type=Path)
    p.add_argument('--build',type=Path);p.add_argument('--bootstrap-seconds',type=float)
    a=p.parse_args()
    if a.build:inventory_snapshot(a.build,a.trace)
    result=inventory_generate(a.trace,a.bootstrap_seconds)
    print(json.dumps(result['graph_coverage'],indent=2))
    print(a.trace/'inventory.md')


def session_timeline(root, stages, rules, processes):
    """Chrome/Perfetto events in microseconds; input timestamps retain ns."""
    events=[]
    for pid,(label,rows) in enumerate((('Stages',stages),('Native rules',rules),('Python children',processes)),1):
        events.append(dict(ph='M',name='process_name',pid=pid,tid=0,args=dict(name=label)))
        for tid,row in enumerate(rows,1):
            start=row.get('start_ns',int(row['start']*1e9))
            end=row.get('end_ns',int(row['end']*1e9))
            command=row.get('command',[])
            events.append(dict(ph='X',pid=pid,tid=tid,ts=start/1000,dur=max(0,end-start)/1000,
                name=row.get('name') or row.get('group') or (Path(command[0]).name if command else 'unknown'),
                args=dict(command=command,status=row.get('status'),resources=row.get('resources'))))
    (root/'timeline.json').write_text(json.dumps(dict(traceEvents=events,displayTimeUnit='ms'))+'\n')


def session_compiler_key(command, directory):
    """Candidate matches only: header/environment equivalence is not proven."""
    if not command or not re.fullmatch(r'clang(?:\+\+)?(?:-\d+)?|cc|c\+\+|guest32-lower', Path(command[0]).name):
        return None
    if not any(arg in ('-c', '-emit-llvm') or arg.startswith('--describe') for arg in command):
        return None
    arguments = iter(command)
    result = []
    for arg in arguments:
        if arg in ('-o', '-MF', '-MT', '-MQ'):
            next(arguments, None)
        else:
            result.append(arg)
    return directory, tuple(result)


def session_report(root, stages, events=None):
    root = Path(root)
    rules, records, by_parent = events or trace_records(root)
    tools, candidates, phases = defaultdict(list), defaultdict(list), {}
    for row in records:
        command = row['command']
        tools[Path(command[0]).name if command else '<empty>'].append(row)
        key = session_compiler_key(command, row['directory'])
        if key:
            candidates[key].append(row)
    for stage in stages:
        rows = [r for r in records if r['phase'] == stage['name']]
        phases[stage['name']] = dict(wall_seconds=stage['end']-stage['start'], status=stage['status'],
            observed_subprocesses=len(rows),
            subprocess_active_wall_seconds=observed_seconds(stage, rows))
    duplicates = [dict(command=list(key[1]), directory=key[0], invocations=len(rows),
        accumulated_seconds=sum(r['end']-r['start'] for r in rows),
        phases=sorted(set(r['phase'] or '<unknown>' for r in rows)))
        for key,rows in candidates.items() if len(rows)>1]
    duplicates.sort(key=lambda row:-row['accumulated_seconds'])
    ranked = sorted([dict(tool=name, invocations=len(rows),
        accumulated_seconds=sum(r['end']-r['start'] for r in rows))
        for name,rows in tools.items()], key=lambda row:-row['accumulated_seconds'])
    parents = []
    for row in records:
        children = by_parent.get(row['pid'], [])
        if children:
            child_wall = observed_seconds(row, children)
            parents.append(dict(command=row['command'], phase=row['phase'],
                observed_wall_seconds=row['end']-row['start'],
                direct_children_active_wall_seconds=child_wall,
                outside_observed_children_seconds=max(0.0,row['end']-row['start']-child_wall)))
    parents.sort(key=lambda row:-row['outside_observed_children_seconds'])
    resource_rows=[]
    for source,rows in [('stage',stages),('rule',rules)]:
        for row in rows:
            resources=row.get('resources',{})
            if resources.get('available'):
                resource_rows.append(dict(scope=source,name=row.get('name') or row.get('group'),
                    command=row.get('command'),**resources['values']))
    memory=sorted(resource_rows,key=lambda r:-r.get('peak_rss_bytes',0))
    result = dict(stages=phases, tools=ranked, repeated_command_candidates=duplicates,
        resource_records=resource_rows,memory_hotspots=memory[:100],
        parent_child_attribution=parents,
        limitations=[
            'Nested process intervals overlap: accumulated seconds are not elapsed savings.',
            'Completion times are when Python observes exit, not kernel exit timestamps.',
            'Native rule records cover build-system rules; subprocess records cover Python-launched children.',
            'Native tools spawning further native children are not traced individually.',
            'Outside observed children includes parent work, I/O, waits and unobserved work; it is not Python CPU time.',
            'Explicit isolated Python startup or a replaced child environment can bypass the observer.',
            'Identical command candidates do not prove identical transitive inputs or environments.',
            'Test start/finish observations and rule overlap are not a reconstructed dependency critical path.',
            'Instrumentation adds Python launcher and record I/O overhead; bootstrap precedes this observer.',
            'Resource peaks from nested or parallel commands cannot be summed into a process-tree peak.',
            'Instruction/cycle counters can exclude descendant processes; stage counters are not whole-build totals and summing rule counters does not establish full coverage.',
            'OS resource counters are not allocation-event history; Instruments allocation captures are separate.',
            'Nanosecond timestamp units do not imply nanosecond timing accuracy.',
            'Instrumented timings are not an uninstrumented performance baseline.'])
    session_timeline(root,stages,rules,records)
    (root/'summary.json').write_text(json.dumps(result, indent=2)+'\n')
    lines = ['Build diagnostic: observed stage wall times']
    lines += [f'{row["wall_seconds"]:9.3f}s  {name}' for name,row in
        sorted(phases.items(),key=lambda item:-item[1]['wall_seconds'])]
    lines += ['', 'Repeated compiler command candidates (overlapping accumulated seconds; not savings)']
    lines += [f'{r["accumulated_seconds"]:9.3f}s  {r["invocations"]} calls  {" ".join(r["command"])[:220]}' for r in duplicates[:20]]
    lines += ['', *result['limitations']]
    (root/'summary.txt').write_text('\n'.join(lines)+'\n')
    return result

def report_main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace',type=Path)
    parser.add_argument('--compare',type=Path)
    args=parser.parse_args()
    current=session_report(args.trace,json.loads((args.trace/'stages.json').read_text()))
    if args.compare:
        before=json.loads((args.compare/'summary.json').read_text())['stages']
        differences={name:dict(before_seconds=before[name]['wall_seconds'],
            after_seconds=row['wall_seconds'],change_seconds=row['wall_seconds']-before[name]['wall_seconds'])
            for name,row in current['stages'].items() if name in before}
        (args.trace/'comparison.json').write_text(json.dumps(dict(stages=differences,
            caveat='Compare matching cache states and profiling settings; one run is not a statistical speedup proof.'),indent=2)+'\n')
    print(args.trace/'summary.txt')
    print(args.trace/'timeline.json')

"""Optional macOS command resource accounting; never an allocation log. MIT."""

resources_FIELDS = {
    'maximum resident set size': 'peak_rss_bytes',
    'peak memory footprint': 'peak_footprint_bytes',
    'instructions retired': 'instructions_retired',
    'cycles elapsed': 'cycles',
    'page reclaims': 'minor_faults',
    'page faults': 'major_faults',
    'voluntary context switches': 'voluntary_context_switches',
    'involuntary context switches': 'involuntary_context_switches',
    'block input operations': 'block_reads',
    'block output operations': 'block_writes',
}


@cache
def resource_counters_available():
    # A sandbox can permit time(1) but deny its clockrate query. Probe once
    # before the build, since retrying a command could apply its effects twice.
    if sys.platform != 'darwin':
        return False
    if 'GEN4_TIME_AVAILABLE' in os.environ:
        return os.environ['GEN4_TIME_AVAILABLE'] == '1'
    try:
        return subprocess.run(['/usr/bin/time', '-l', '-o', os.devnull, '/usr/bin/true'],
                              stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def resources_instrument(command, output):
    command = list(map(str, command))
    if not resource_counters_available():
        return command, None
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    return ['/usr/bin/time', '-l', '-o', str(output), *command], str(output)


def resources_read(path):
    if path is None:
        return dict(available=False,reason='macOS resource accounting unavailable')
    try:
        raw=Path(path).read_text()
    except OSError as error:
        return dict(available=False,reason=str(error))
    values={}
    for number,label in re.findall(r'^\s*(\d+)\s+([^\n]+?)\s*$',raw,re.M):
        if label in resources_FIELDS:values[resources_FIELDS[label]]=int(number)
    cpu=re.search(r'([\d.]+) real\s+([\d.]+) user\s+([\d.]+) sys',raw)
    if cpu:
        values.update(time_tool_wall_seconds=float(cpu[1]),cpu_user_seconds=float(cpu[2]),cpu_system_seconds=float(cpu[3]))
    if not values:
        return dict(available=False,reason='No resource counters were recorded',raw=raw)
    try:
        Path(path).unlink()
    except OSError:
        pass  # Cleanup must not change a successful command's status.
    return dict(available=True,source='/usr/bin/time -l',values=values,
                allocation_events_recorded=False,
                scope='OS command resource accounting; instruction/cycle counters can exclude descendants and are not whole-process-tree totals; memory peaks are not simultaneous process-tree totals; CPU times have the precision printed by time')


def build_activity(line):
    """Recognize actual Make/compiler output without estimating CPU work."""
    if 'semantic slots:' in line:
        return 'CPU-heavy: ABI census and analysis'
    if ('provider-closure170/complete.stamp' in line or
            re.match(r'^(described|frontend)\s+\d+', line)):
        return 'CPU-heavy: provider pipeline'
    if 'guest32-shared/complete' in line:
        return 'CPU-heavy: guest image compilation'
    for group, label in [('messages', 'text encoding'), ('graphics', 'graphics and resource staging'),
                         ('data', 'scripts, map events and data records')]:
        if f'Generating declared {group} assets' in line:
            return 'Assets: ' + label
    if 'Preparing declared native sources' in line:
        return 'Source adaptations'
    if 'guest32-lower.dir/' in line or 'guest32-codegen.dir/' in line:
        return 'Compiler tool compilation'
    if 'Linking ' in line:
        return ('Native image linkage' if re.search(r'(?:heartgold|platinum)_image_', line) else
                'Executable linkage' if re.search(r'[ /](?:heartgold|platinum)$', line) else 'Linking')
    if 'Native overlay preflight' in line:
        return 'Image/import validation'
    if 'Generating generated/' in line:
        return 'Assets: conversion/archive'
    if 'Generating ' in line:
        return 'Source generation'
    if 'Building ' in line:
        return 'Compiling'
    return None


def native_component_timings(build, since_ns):
    """Only profiles written during this build; never display stale timings."""
    build = Path(build)
    result = {}
    def fresh(relative):
        path = build / relative
        if not path.is_file() or path.stat().st_mtime_ns < since_ns:
            return None
        return json.loads(path.read_text())
    for group, label in [('messages', 'Text encoding'), ('graphics', 'Graphics/resource staging'),
                         ('data', 'Scripts/events/data records')]:
        profile = fresh(f'asset-plans/{group}-profile.json')
        if profile:
            result[label] = dict(seconds=profile['seconds'], executed=profile['executed'], jobs=profile['jobs'])
    profile = fresh('provider-closure170/backend-profile.json')
    if profile:
        result['Provider backend'] = dict(seconds=profile['total_seconds'],
            lowering_seconds=profile['lower_batch_seconds'],
            codegen_publication_seconds=profile['codegen_and_publication_seconds'])
    profile = fresh('provider-closure170/finish-profile.json')
    if profile:
        result['Provider pipeline (includes backend)'] = dict(seconds=profile['total_seconds'])
    return result


def build_file(line):
    match = re.search(r'Building \S+ object .+?\.dir/(.+)\.o$', line)
    if match:
        return match[1]
    match = re.search(r'(?:Generating|Linking (?:CXX|C|ASM) (?:executable|shared library|static library)) (.+)$', line)
    return match[1] if match else None


def configuration_command(root, build, compiler, cxx, python, tracing, libraries):
    options = dict(CMAKE_C_COMPILER=compiler, CMAKE_CXX_COMPILER=cxx,
                   CMAKE_OBJCXX_COMPILER=cxx, Python3_EXECUTABLE=python,
                   CMAKE_MAKE_PROGRAM=str(Path(compiler).with_name('ninja')),
                   CMAKE_BUILD_TYPE=os.environ['GEN4_CMAKE_BUILD_TYPE'],
                   GEN4_OUTPUT_ROOT=os.environ['GEN4_OUTPUT_ROOT'],
                   GEN4_TRACE_BUILD='ON' if tracing else 'OFF')
    options.update((key, str(path)) for key, path in libraries.items())
    mode = root.name.upper() + '_AUDIO_RENDERER'
    options[mode] = os.environ.get(mode, 'original')
    cache = build / 'CMakeCache.txt'
    values = dict(re.findall(r'^([^#/:\n][^:\n]*):\w+=(.*)$', cache.read_text(), re.M)) if cache.is_file() else {}
    # CMake's automatic compiler-change reset drops the other -D options,
    # including the managed Python path and Platinum's asset directory.
    changed = any(key in values and values[key] != options[key]
                  for key in ('CMAKE_C_COMPILER', 'CMAKE_CXX_COMPILER', 'CMAKE_OBJCXX_COMPILER'))
    if root.name == 'heartgold':
        options.update(HEARTGOLD_BUILD_GAME='ON', HEARTGOLD_NATIVE_OVERLAYS='ON')
    else:
        options['PLATINUM_ASSETS'] = os.environ['PLATINUM_ASSETS']
        if 'PLATINUM_SOURCE' in os.environ:
            options['PLATINUM_SOURCE'] = os.environ['PLATINUM_SOURCE']
    expected = dict(options, CMAKE_HOME_DIRECTORY=str(root), CMAKE_GENERATOR='Ninja')
    if (build / 'build.ninja').is_file() and all(values.get(k) == v for k, v in expected.items()):
        return ['cmake', '--build', str(build), '--target', 'build.ninja']
    return ['cmake', *(['--fresh'] if changed else []), '-S', str(root), '-B', str(build), '-G', 'Ninja',
            *(f'-D{key}={value}' for key, value in options.items())]


class Runner:
    def __init__(self, build, verbose=False):
        self.logs = Path(build) / 'logs'
        self.logs.mkdir(parents=True, exist_ok=True)
        self.verbose = verbose
        self.tty = sys.stdout.isatty() and not verbose
        self.timings = {}
        self.stages = []
        self.trace = None
        if os.environ.get('GEN4_TRACE_BUILD', os.environ.get('HEARTGOLD_TRACE_BUILD')) == '1':
            self.trace = self.logs / ('run-trace-' + str(time.time_ns()))
            (self.trace / 'subprocesses').mkdir(parents=True)
            (self.trace / 'rules').mkdir()
            (self.trace / 'clock.json').write_text(json.dumps(dict(
                clock='monotonic',resolution_seconds=time.get_clock_info('monotonic').resolution,
                units='integer nanoseconds',allocation_events_recorded=False,
                caveat='Timestamp units are not measurement accuracy. Allocation history requires a separate Instruments capture.'),indent=2)+'\n')
            (self.trace / 'initial-state.json').write_text(json.dumps(dict(
                build=str(Path(build).resolve()),
                existing_cmake_cache=(Path(build)/'CMakeCache.txt').exists(),
                existing_executable=(Path(build) / os.environ['GEN4_GAME']).exists(),
                note='Existing outputs are retained. This run is not necessarily a fresh build.'), indent=2)+'\n')
            print('Single-run diagnostic: ' + str(self.trace), flush=True)

    def finish(self, bootstrap):
        if self.trace:
            inventory_generate(self.trace, bootstrap, summarize=True)
            print(f"Diagnostic report  {self.trace / 'summary.txt'}")

    def run(self, stage, command, env=None, timeout=None):
        start_ns=time.monotonic_ns();start=start_ns/1e9
        wall_start_ns = time.time_ns()
        test_events = []
        if self.trace:
            env = dict(os.environ if env is None else env)
            observer = Path(__file__).resolve().parent / 'build_trace'
            env.update(HEARTGOLD_RUN_TRACE=str(self.trace), HEARTGOLD_TRACE_PHASE=stage,
                       GEN4_TIME_AVAILABLE=str(int(resource_counters_available())),
                       PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=str(observer) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else ''))
            if stage == 'Native build':
                env['HEARTGOLD_COMMAND_TRACE'] = str(self.trace / 'rules')
        log_path = self.logs / (stage.lower().replace(' ', '-') + '.log')
        print(stage, flush=True)
        tail = deque(maxlen=30)
        errors = deque(maxlen=15)
        progress = None
        label = stage
        heavy = False
        last_bucket = -1
        milestones = set()
        recent_files = deque(maxlen=3)
        panel_lines = 0
        def clear_display():
            nonlocal panel_lines
            if panel_lines:
                print('\r' + (f'\033[{panel_lines-1}A' if panel_lines > 1 else '') + '\033[J', end='', flush=True)
                panel_lines = 0
        actual,resource_path=(resources_instrument(command,self.trace/'resources'/(str(len(self.stages))+'.txt'))
                              if self.trace else (command,None))
        child = subprocess.Popen(actual, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 env=env, start_new_session=True)
        previous = {}
        def stop(signum, frame=None):
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, stop)
        pending = b''
        deadline = start + timeout if timeout else None
        timed_out = False
        try:
            with log_path.open('wb') as log, selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                eof = False
                # A process may close both output streams long before it exits.
                while not eof or (deadline and child.poll() is None):
                    if deadline and time.monotonic() >= deadline:
                        stop(signal.SIGKILL if timed_out else signal.SIGTERM)
                        timed_out = True
                        deadline = time.monotonic() + 5
                    for key, _ in selector.select(timeout=0.15):
                        data = os.read(key.fileobj.fileno(), 65536)
                        if not data:
                            selector.unregister(key.fileobj)
                            eof = True
                            break
                        log.write(data)
                        log.flush()
                        pending += data
                        lines = pending.split(b'\n')
                        pending = lines.pop()
                        for raw in lines:
                            line = raw.decode(errors='replace').rstrip('\r')
                            if self.trace and stage == 'Testing' and re.search(r'Start\s+\d+:|\d+/\d+ Test\s*#', line):
                                test_events.append(dict(observed=time.monotonic(), line=line))
                            tail.append(line)
                            if re.search(r'error:|Error:|FAILED:|Undefined symbols|missing include', line):
                                errors.append(line)
                            if self.verbose:
                                print(line, flush=True)
                            elif line.startswith('-- HeartGold:'):
                                if self.tty:
                                    clear_display()
                                print(line, flush=True)
                            filename = build_file(line) if stage == 'Native build' else None
                            if filename and (not recent_files or recent_files[-1] != filename):
                                recent_files.append(filename)
                            counter = re.search(r'\[HG:(\d+)/(\d+)\]', line)
                            make = re.search(r'\[\s*(\d+)%\]', line)
                            test = re.search(r'(\d+)/(\d+) Test\s*#', line)
                            match = counter or test
                            if match:
                                progress = tuple(map(int, match.groups()))
                            if make:
                                percent = int(make[1])
                                progress = (max(percent, progress[0] if progress else 0), 100)
                            if 'Built target heartgold_guest32_provider_closure' in line:
                                heavy = False
                            activity = build_activity(line) if stage == 'Native build' else None
                            if activity and (not heavy or activity.startswith('CPU-heavy:')):
                                if activity != label:
                                    label = activity
                                    if self.verbose and label.startswith('CPU-heavy:'):
                                        print(f'{label} | {time.monotonic()-start:.1f}s elapsed', flush=True)
                                heavy = activity.startswith('CPU-heavy:')
                            if not self.tty and not self.verbose:
                                bucket = (progress[0]*10//progress[1]) if progress and progress[1] else -1
                                detail = re.match(r'^(semantic slots:|described\s+\d+|frontend\s+\d+)', line)
                                if label not in milestones or bucket > last_bucket or detail:
                                    percent = (f' | graph {progress[0]*100//progress[1]}%' if progress and stage == 'Native build'
                                               else f' | tests {progress[0]}/{progress[1]}' if progress and stage == 'Testing' else '')
                                    message = line if detail else label
                                    print(f'{message}{percent} | {time.monotonic()-start:.1f}s elapsed', flush=True)
                                    milestones.add(label)
                                last_bucket = max(last_bucket, bucket)
                    if self.tty:
                        elapsed = time.monotonic() - start
                        if progress and progress[1]:
                            done, total = progress
                            bar = 14
                            width = min(bar, bar * done // total)
                            count = '' if stage == 'Native build' else f' {done}/{total}'
                            display = f"[{'=' * width}{' ' * (bar-width)}] {100*done//total:3}%{count}"
                        else:
                            display = '|/-\\'[int(elapsed * 5) % 4]
                        kind = ' graph' if stage == 'Native build' else ''
                        columns = max(40, shutil.get_terminal_size((110, 24)).columns) - 1
                        rows = [f'{label} {display}{kind} | stage {elapsed:.0f}s elapsed']
                        rows += [('  `- ' if i == len(recent_files)-1 else '  |- ') + name
                                 for i, name in enumerate(recent_files)]
                        rows = [row if len(row) <= columns else row[:columns-4]+' ...' for row in rows]
                        clear_display()
                        print('\n'.join(rows), end='', flush=True)
                        panel_lines = len(rows)
                if pending:
                    tail.append(pending.decode(errors='replace'))
                    if self.verbose:
                        print(tail[-1], flush=True)
                status = child.wait()
                if timed_out:
                    tail.append('Diagnostic deadline reached; runtime success is unverified.')
                    status = 124
        finally:
            if child.poll() is None:
                stop(signal.SIGTERM)
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    stop(signal.SIGKILL)
                    child.wait()
            child.stdout.close()
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            if self.tty:
                clear_display()
        end_ns=time.monotonic_ns();end=end_ns/1e9
        self.timings[stage] = round(end - start, 3)
        row=dict(name=stage,start=start,end=end,start_ns=start_ns,end_ns=end_ns,
                 elapsed_ns=end_ns-start_ns,status=status,command=list(map(str,command)))
        if self.trace:row['resources']=resources_read(resource_path)
        self.stages.append(row)
        if stage == 'Native build' and not status:
            components = native_component_timings(self.logs.parent, wall_start_ns)
            (self.logs / 'native-components.json').write_text(json.dumps(dict(
                caveat='Measured components overlap and nest; these are not an elapsed-time partition.',
                components=components), indent=2) + '\n')
            if components:
                print('Measured native components (overlap; do not add):', flush=True)
                for name, profile in components.items():
                    detail = (f"; {profile['executed']}/{profile['jobs']} generated" if 'executed' in profile else
                        f"; lowering {profile['lowering_seconds']:.2f}s, codegen/publication {profile['codegen_publication_seconds']:.2f}s"
                        if 'lowering_seconds' in profile else '')
                    print(f"  {name}: {profile['seconds']:.2f}s{detail}", flush=True)
        if self.trace:
            (self.trace/'stages.json').write_text(json.dumps(self.stages, indent=2)+'\n')
            if stage == 'Testing':
                (self.trace / 'test-events.json').write_text(json.dumps(test_events, indent=2)+'\n')
                report_file = Path(env.get('GEN4_OUTPUT_ROOT', self.logs.parent)) / 'logs/tests/tests.xml'
                if report_file.is_file() and report_file.stat().st_mtime_ns >= wall_start_ns:
                    shutil.copyfile(report_file, self.trace / 'tests.xml')
            if status:
                session_report(self.trace, self.stages)
        if stage == 'Native build' and env and env.get('HEARTGOLD_COMMAND_TRACE'):
            summary = report(env['HEARTGOLD_COMMAND_TRACE'], start, end)
            print('Native wall-time partition (overlap shown explicitly):', flush=True)
            for name, seconds in summary['wall_partition'].items():
                print(f'  {seconds:.3f}s | {name}', flush=True)
            print('Command trace: ' + env['HEARTGOLD_COMMAND_TRACE'], flush=True)
        (self.logs / 'timings.json').write_text(json.dumps(self.timings, indent=2) + '\n')
        print(f'{stage}: {"FAILED" if status else "complete"} ({self.timings[stage]:.1f}s)', flush=True)
        if stage == 'Testing' and not self.verbose:
            print(log_path.read_text(), end='', flush=True)
            if status:
                raise SystemExit(status if status > 0 else 128 - status)
        if status:
            print('\n'.join(errors), file=sys.stderr)
            print('\n'.join(tail), file=sys.stderr)
            print(f'Full log: {log_path}', file=sys.stderr, flush=True)
            raise SystemExit(status if status > 0 else 128 - status)

if __name__ == '__main__':
    if len(sys.argv)>2 and sys.argv[1]=='--task':
        task=sys.argv[2]
        del sys.argv[1:3]
        {'report':report_main,'inventory':inventory_main}[task]()
    else:
        sys.exit(launch(sys.argv[1], sys.argv[2:]))
