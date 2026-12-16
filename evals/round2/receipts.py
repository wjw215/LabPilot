"""Labels and amounts are constructed from transaction components before calling the app."""
from .protocol import *
from .rag import write
from evals import suites
def amount(cents):return f'{cents//100}.{cents%100:02}'
def build():
    rows=[dict(x,group='legacy-'+x['category'],split='dev',kind='regression') for x in suites.inputs('receipts')]
    for cat,prefix in [('设备耗材','H'),('API 服务','S'),('云算力','G'),('差旅','T')]:
        for i in range(5):
            group=prefix+str(i)
            a=1080+317*i+ord(prefix)
            b=6097+1201*i+ord(prefix)
            total=a+b
            def add(label,docs,issues=(),paid=total,**kwargs):
                rows.append(dict(id=group+'-'+str(len(rows)),split='dev' if i==0 else 'test',group=group,kind=label,category=cat,docs=docs,issues=list(issues),paid_cents=paid,**kwargs))
            if prefix=='H':
                ref=f'ORD-43{i}'
                order=f'订单 金额: {amount(total)} 订单编号: {ref}'
                pay=lambda n:f'支付成功 实付金额: {amount(n)} 订单号: {ref}'
                inv=lambda n,r=ref,num='A':f'发票 价税合计: {amount(n)} 订单号: {r} 发票号码: SYN-80{i}{num}'
                base=[order,pay(a),pay(b)]
                add('拆分支付与开票',base+[inv(a),inv(b,num='B')])
                add('缺票',base,['缺少发票'])
                if i==0:
                    add('账本差一分',base+[inv(total)],['登记实付与凭证合计不一致'],purchase={'reported_paid_cents':total+1})
                    add('同文件重复导入',base+[inv(total)]*2)
                elif i==1:
                    add('重复票号不同金额',base+[inv(a),inv(b)],['发票号码重复'])
                    add('错订单且差一分',base+[inv(total-1,'ORD-00')],['订单编号不一致','发票合计'])
                elif i==2:
                    add('跨事项复用票号',base+[inv(total)],['其他事项存在相同发票号'],other=inv(total,'OTHER-03'))
                    add('双重登记冲突',base+[inv(total)],['登记订单号与凭证不一致','登记实付与凭证合计不一致'],purchase={'order_no':'OTHER-04','reported_paid_cents':total+1})
                elif i==3:
                    add('支付断档',[order,pay(b),inv(total)],['订单合计','发票合计'],paid=b)
                    add('付款商户不同',[order+'\n商户: 甲',pay(a)+'\n商户: 乙',pay(b),inv(total)],['商户名称不同'])
                else:
                    add('票面无单号',base+[f'发票 价税合计: {amount(total)}'],['订单号不完整'])
                    add('缺单且少开',[pay(a),pay(b),inv(total-1)],['缺少订单','发票合计'])
            elif prefix in ('S','G'):
                fund=lambda n:f'充值金额: {amount(n)}'
                bill=[f'2025-12 账单 实际消费: {amount(a)}',f'2026-01 账单 实际消费: {amount(b)}']
                inv=lambda n:f'发票 价税合计: {amount(n)}'
                payment=lambda n:f'支付成功 金额: {amount(n)}'
                credit=total+9876
                add('跨年分票',[fund(credit),*bill,inv(a),inv(b)])
                add('充值冒充消费',[fund(credit),*bill,inv(credit)],['发票合计'])
                if i==0:
                    add('缺消费明细',[fund(credit),inv(total)],['需核对账单'],paid=None)
                    add('仅有消费',bill,['需核对发票','请补充支付或充值'])
                elif i==1:
                    add('消费差一分',[fund(total-1),*bill,inv(total)],['消费高于'])
                    add('资金与票都不足',[payment(a),*bill,inv(a)],['消费高于','发票合计'])
                elif i==2:
                    add('支付充值重复计入风险',[payment(credit),fund(credit),*bill,inv(total)])
                    add('不同资金数且超开',[payment(credit+1),fund(credit),*bill,inv(credit)],['支付和充值金额不一致','发票合计'])
                elif i==3:
                    add('少一个月',[fund(credit),bill[0],inv(total)],['发票合计'],paid=a)
                    add('缺资金且少票',bill+[inv(b)],['请补充支付或充值','发票合计'])
                else:
                    add('部分充值和支付不符',[fund(a),payment(credit),*bill,inv(total)],['支付和充值金额不一致','消费高于'])
                    add('混入差旅',[fund(credit),*bill,inv(total),'高铁票 票价: 93.00 2026-01-02'],['其他类型'])
            else:
                ym=f'2026-0{i+1}-'
                plan=f'行程单 {ym}02 {ym}06'
                train=lambda d:f'高铁票 票价: {amount(a)} {ym}{d}'
                stay=lambda start,end,n=b:f'住宿票 住宿金额: {amount(n)} {ym}{start} {ym}{end}'
                pay=f'支付成功 金额: {amount(total+1)}'
                add('行程首尾',[plan,train('02'),stay('03','06')])
                add('越界且支付多一分',[plan,train('01'),stay('02','06'),pay],['票据日期超出','支付与交通'])
                if i==0:
                    add('缺行程',[train('02'),stay('03','05')],['请补充行程单'])
                    add('返程超期',[plan,train('07'),stay('03','05')],['票据日期超出'])
                elif i==1:
                    add('同日离店入住',[plan,stay('02','04',a),stay('04','06')])
                    add('交叠一夜',[plan,stay('02','05',a),stay('04','06')],['住宿日期重叠'])
                elif i==2:
                    add('零夜住宿',[plan,train('03'),stay('04','04')],['入住日期应早于'])
                    add('反向区间且越界',[plan,train('03'),stay('07','02')],['入住日期应早于','票据日期超出'])
                elif i==3:
                    add('返程当天',[plan,train('06'),stay('02','05')])
                    add('交通缺日且住宿超期',[plan,f'高铁票 票价: {amount(a)}',stay('02','07')],['交通票缺少日期','票据日期超出'])
                else:
                    add('同日两程',[plan,train('02'),f'高铁票 票价: {amount(b)} {ym}02'])
                    add('缺交通住宿',[plan,pay],['请提供交通票或住宿票','支付与交通'],paid=0)
    return rows

def main():
    rows=build()
    assert len({(tuple(r['docs']),r.get('other'),json.dumps(r.get('purchase'),sort_keys=True)) for r in rows if r['kind']!='regression'})==80
    if not (DATA/'receipt.jsonl').exists():write('receipt',rows)
    assert rows==read('receipt')
    for row in freeze('receipt',[Path(__file__),ROOT.parent/'suites.py']):
        out=RUN/'receipt'/(row['id']+'.json')
        if not out.exists():
            try:result=suites.receipt(row)
            except Exception as exc:result=dict(error=type(exc).__name__)
            save(out,result)
if __name__=='__main__':main()
