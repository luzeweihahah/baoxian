"""Write the concise #167 receipt from the completed live replay."""
import sys
sys.dont_write_bytecode=True
from brochure import read,sha
from fix167 import OUT


def summarize():
    comparison=read(OUT/'comparison.json')
    proof=read(OUT/'cases.json')
    assert sha((OUT/'cases.json').read_bytes())==comparison['code']['cases.json']
    rows=[]
    for c in proof['cases']:
        v=comparison['cases'][c['id']]
        details=c['conditions']
        paid=details.get('annual_premium',details.get('single_premium'))
        sex='男' if details['sex']=='male' else '女'
        pay=str(details['payment_years'])+'年' if details['payment_years'] else '趸交'
        assert v['after']['linked']==7*c['year_count']
        rows.append(f"|{c['id'].split('-')[-1]}|{'、'.join(map(str,c['pages']))}|{details['age']}岁{sex}，{pay}，{paid}元|"
                    f"{c['rate_basis']}|{c['verified_basis']}|{v['counts']['over_one']}|{v['counts'].get('one',0)}|"
                    f"{v['after']['linked']}|")
    counts=comparison['before']
    by_col='、'.join(f"{''.join(label.split())} {n} 格" for label,n in comparison['over_one_by_column'].items())
    report=f"""# 工银安盛人寿盛佑颐养25养老年金保险（#167）演示对照

**差额出现在实际展示金额。** 以 release-03 快照在内存应用 numeric、brochure、evidence 三组映射，
加载 evidence.install()，通过开发版 live.run_trial 比较修正前后结果。按 app.js 的 renderTable 取展示值，
先取近似显示，再判缺项，最后取计算金额。原格保留作对照。

修正前 952 个披露金额中，{counts['equal']} 格等值、{counts['one']} 格差 1 元、
{counts['over_one']} 格差额超过 1 元。超 1 元部分分布为{by_col}。
在相同条件下按出版案例的整数基本保额重新计算后，{comparison['after_equal']} 个金额与说明书一致。
试算走隔离进程，不改原件、旧回执、发布版本及共用引擎。

|示例|说明书页|条件及保费|费率换算保额|案例保额|原差额超 1 元|原差 1 元|修正后相符|
|---|---|---|---:|---:|---:|---:|---:|
""" + '\n'.join(rows)+f"""

## 原件和推导

- 对保留批次原件复核 SHA256，使用 PDFium 直接读取说明书 670 第 4 至 9 页全部 136 行，
  校验案例、年份、年龄和金额，并与独立冻结参照、最新合并表区及演示原格比对。费率表 669 第 1 页按每千元保费列示，
  现金价值表 671 第 1 至 3 页按每千元基本保额列示。核对原件行与已验证数值业务键，跨页沿用同一性别与交费期。
- 条款 668 第 2 页第 1.5 条把基本保险金额约定在保险单上。第 3 页第 1.7、1.8 条给出首次领取、年金、身故和满期的计算依据。
  分别用首领年金除以已交费年度数、满期金扣除累计保费后除以已交费年度数核对案例保额。
  八案的两条推导一致，均对应费率换算值向上取整至元。用此候选值及逐年现价原格再独立复算七列。
- 示例一为 45 岁女性，年交 10 万元，5 年交。费率原格 23.621262，换算为 2362.1262 元。
  第 13 年首领年金 11815 元、满期金 511815 元，两者都支持案例基本保额 2363 元。
  第 1 年现价单元值 17015.53，按 2363 元计算得 40207.69739 元。
  按说明书第 9 页整数展示后为 40208 元，原试算展示 40193 元。

## 适用范围与验收

- 原件未给通用基本保额进位规则。仅当版本、核验映射和八案之一的输入都匹配时，按已核实的演示口径重新计算。
  适用整张逐年表，包括说明书未逐行列出的年份。展示附注说明案例依据。保费换算工具、其他保费或显式基本保额输入不套用该规则。
  说明书第 9 页的四舍五入规定用于最终显示，不据此推断基本保额的进位规则。
- 同案和两倍保费各 8 组，修正前后分别逐年核验全部 11 张表。
  每轮同案 {comparison['full_cells_each_pass']} 个金额位置，含重复表样。两倍保费 {comparison['variant_cells_unchanged']} 个金额位置全部与改前一致。
  两组输入分别与独立公式复算对照，未用原格回填。另测 0 岁男、女十年交第 104 年，原表井号仍令现价及其身故依赖缺失。
- [案例及原件摘要](cases.json) · [全部差额坐标、前后值和试算摘要](comparison.json)。
  comparison.json 中 cases 下的 differences 数组含全部偏差，bucket 为 over_one 或 one，行列从 0 起算。
  amount 为修正后展示，before 为原展示，pdf 为原件金额。
- [输入范围检查](guards.json) 验证 8 组同案命中及 80 组越界拒绝，含保费正负 1 元、用保额反算、变更年龄、性别、期间、领取频率、起领年龄、身故情景和版次。此项只测试条件筛选。

## 复跑和接入

在 新开发 目录执行，去掉 --fast 可关闭单款观察值和登记校验缓存。

~~~powershell
.venv-python/Scripts/python.exe -X utf8 scripts/review_refresh/fix167_check.py --fast
.venv-python/Scripts/python.exe -X utf8 scripts/review_refresh/fix167_report.py
~~~

隔离候选沿用原有三组 apply，在 evidence.install() 后调用 fix167.install() 一次。
将 fix167.py、cases.json 加入候选回放依赖，刷新 #167 的回放。该安装只在当前进程生效。
"""
    (OUT/'README.md').write_text(report,encoding='utf8')
    print(by_col)


if __name__=='__main__':
    summarize()

