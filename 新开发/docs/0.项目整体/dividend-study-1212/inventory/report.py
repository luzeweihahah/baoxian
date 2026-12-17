"""Generate readable results and verify local workbook integrity and denominators."""
from inventory import HERE,ROOT,json,hashlib
def load(p):return json.loads((HERE/p).read_bytes())
inv=load('inventory.json')
for x in inv['books']:
    assert hashlib.sha256((ROOT/x['name']).read_bytes()).hexdigest()==x['sha256']
samples={**load('benchmark.json'),**load('additional.json')}
entries=[(s,p,d) for s in samples.values() for p,d in s['from_five'].items()]
n=sum(d['cases'] for _,_,d in entries)
m=sum(d['metrics']['all']['premium']['n'] for _,_,d in entries)
assert n==2758 and m==195704 and len(inv['products'])==31
for s in samples.values():
    assert s['cache_check']['max_error']<.001
for s,p,d in entries:
    for key in ['all','paid','post_comparable']:
        o=d['metrics'][key]
        assert len(set(z['n'] for z in o.values()))==1
    assert d['metrics']['all']['premium']['n']==sum(d['metrics'][key]['premium']['n'] for key in ['both_paying','transition','paid'])
doc=['# Excel 计算器独立对照','',
'目录为用户指定的桌面文件夹「要计算产品20250509」。58 个文件按 SHA-256 均不同，57 个可读，其中 56 个可读的 XML 工作簿均检测到公式，另有 1 个二进制工作簿只读取文本。昆仑健康安享金生计算器的一个 .xls 文件要求密码，未解锁。文件名、工作表名称与可读文本都没有确认与目前 31 款产品同名同版的工作簿。四字近似匹配仅见年份等片段。未对不可读内容作判断。','',
'筛选 6 份可读取精算数值与展示公式的文件，从源表按条件键重建查表，再与文件内 317 个已保存的输出值核对，最大差低于 0.001 元。只读取本地单元格，无宏、无外链刷新、无 Excel 原件保存。未执行整个 Excel 的重新计算。6 份中 5 份提供 5 年交和其他缴费期，可用于检验方法。1 份只有趸交，只核查表口径。全体文件摘要和逐产品匹配结果见 [inventory.json](inventory.json)。','',
'|工作簿|基础表|核对首格|核对点|缴费期（1 表示趸交）|','|---|---|---|---:|---|']
for s,ref in zip(samples.values(),['DIV_SYS H 列 / Cal N8','DIV_SYS H 列 / Cal M8','周年红利（中）G 列 / 稳如意（分红型）I27','周年红利（中）F 列 / 国华鸿运福（分红）保险 I28','累计红利保额 I 列 / 计算器 K11','累计红利保额 I 列 / 计算器 J11']):
    a,b=ref.split(' / ')
    doc.append(f"|{s['name']}|{a}|{b}|{s['cache_check']['cached']}|{', '.join(map(str,s['terms']))}|")
doc+=['','## 5 年交推其他条件','',
f'固定性别、投保年龄、保险期间及每次缴费 10 万元，使用同一工作簿的 5 年交曲线为参考。每个目标条件组合由性别、年龄、缴费期间及保险期间确定，共 {n:,} 组、{m:,} 个保单年度。每个目标横跨多个年度，同一来源可能服务多个目标，这些点并非统计独立样本。以表内有值且费率支持的组合为准，不代表渠道投保规则全部匹配。各项均为正常情景，无减保。','',
'鸿享金生取累计红利保额相邻年度差得到年度新增保额。鸿赢金生虽有同名数据表，实际演示列是年度现金红利，直接使用。另三款按年度红利取数。区分每千元与每百元保费的基数。终身样本按展示公式截到 105 岁，保留实际披露年限。','',
'表中数字都是 WAPE（%），分母为同一行对应年段所有实际金额绝对值之和。每组方法评分使用相同目标年度。同比较组绝对值较大的年份权重更高。分段 MAE、最大误差和第一个完全缴清年度再取点的结果见 [前四份结果](benchmark.json) 和 [后两份结果](additional.json)。','',
'- 已交法按各年累计已交保费比换算。保额法按基本保额乘各年已缴期数占应缴期数的比重换算。现价法按同年年末现价比换算，到双方都缴清的当年固定比例。三种方法都不用目标红利。','- 校准法只取目标在最后缴费年 b 的一个年度红利或新增保额，b 为 5 和目标缴费年数的较大者。按该点目标与参考的比值乘参考后续年度值，测试从 b+1 开始。该值不能从单个 5 年交案例直接取得。','- 报告中每个年度的参考值都来自工作簿。若只有稀疏的说明书，还会产生额外插值误差。','',
'|工作簿|5 年交转|组合|年数合计|全期已交|全期保额|全期现价|缴清后已交|缴清后保额|缴清后单点校准|','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
for s,p,d in entries:
    a,b=d['metrics']['all'],d['metrics']['paid']
    vals=[a['premium'],a['sa_progress'],a['cv_at_cutoff'],b['premium'],b['sa_progress'],b['one_point']]
    doc.append('|'+s['name'].replace('NEW——','').split('计算器')[0].split('（分红型）')[0]+'|'+('趸交' if p=='1' else p+'年交')+f"|{d['cases']}|{a['premium']['n']}|"+'|'.join(f"{v['wape']:.3f}" for v in vals)+'|')
doc+=['','## 复跑','',
'在此目录用 Python 执行 inventory.py、benchmark.py、additional.py、report.py。inventory.py 的第一个可选参数为工作簿目录，其余脚本默认读取同一桌面路径。二进制解析用 python-calamine，工作簿位置由盘点清单确定并校验字节身份。trace_cells.py 是源表定位辅助脚本。未对新书或生产服务发起请求。']
(HERE/'README.md').write_text('\n'.join(doc)+'\n',encoding='utf8')
print(n,m)

