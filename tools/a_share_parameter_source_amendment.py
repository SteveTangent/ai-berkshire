"""Create a separate source-bound settlement dataset; never overwrite history."""
from copy import deepcopy
import hashlib
from pathlib import Path
from a_share_portfolio_io import atomic_write_json, digest, read_gzip_json, read_json, write_gzip_json

FORK=Path(__file__).resolve().parents[1]
WORK=FORK/'local/parameter-search-source-amendment-20260906'
BASE=FORK/'local/ten-session-portfolio-20260905/raw-outcomes.json.gz'


def apply():
    output=WORK/'raw-outcomes-amended-v2.json.gz';receipt=WORK/'receipt-v2.json'
    assert not output.exists() and not receipt.exists()
    data=read_gzip_json(BASE)
    assert data['payload_sha256']=='99a0ce1f53869e7c173790ceb6c32b3f0c418622616e2aa28113c0030ed776c2'
    original=deepcopy(data);sources=[]
    for name,url in [
        ('600989-20220512.pdf','https://pdf.dfcfw.com/pdf/H2_AN202205041563491509_1.pdf'),
        ('605580-2023-annual.pdf','https://static.cninfo.com.cn/finalpage/2024-04-18/1219652758.PDF'),
        ('605580-completion-proof.pdf','https://pdf.dfcfw.com/pdf/H2_AN202408191639340868_1.pdf')]:
        p=WORK/name;assert p.read_bytes().startswith(b'%PDF')
        sources.append({'path':str(p.relative_to(FORK)),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'url':url})
    audits=[]
    for symbol,day in [('600989.SH','20220512'),('605580.SH','20230509')]:
        sec=data['securities'][symbol];matches=[r for r in sec['dividend'] if r['ex_date']==day];assert len(matches)==1
        row=matches[0];before=deepcopy(row)
        assert not any(e['ex_date']==day for e in sec.get('corporate_action_evidence',[]))
        if symbol=='600989.SH':
            assert row['cash_div_tax']=='0.2648' and row['stk_div']=='0.000000'
            # Original restricted-share value is retained in the source receipt.
            # The account holds ordinary freely tradable shares, per issuer p1-3.
            row['cash_div_tax']='0.3210'
            proof={k:row[k] for k in ('ts_code','ex_date','cash_div_tax','stk_div','stk_bo_rate','stk_co_rate')}
            proof.update({'source_sha256':sources[0]['sha256'],'reference_cash_div_tax':'0.28','reference_stk_div':'0'})
            explanation='Issuer 2022-018 p1-3: ordinary free shares receive 0.3210; 0.2648 is restricted shares; exchange reference deducts 0.28. Original provider cash_div text is retained as unused source text.'
        else:
            assert row['cash_div_tax']=='0.6' and row['stk_co_rate']==row['stk_div']=='0.400000'
            tax=read_json(FORK/'config/a_share_portfolio_company_action_supplements.json')['records'][0]['evidence']
            proof={k:row[k] for k in ('ts_code','ex_date','cash_div_tax','stk_div','stk_bo_rate','stk_co_rate')}
            proof.update({'source_sha256':sources[1]['sha256'],'share_premium_capital_reserve_non_taxable':True,
                'new_share_holding_period_basis':tax['new_share_holding_period_basis'],'new_share_acquisition_date':day,
                'holding_period_policy_source_sha256':tax['holding_period_policy_source_sha256']})
            explanation='2023 annual report capital reserve note: 80 million transfer from share premium; issuer 2024-017 p2 confirms cash 0.6, reserve shares 0.4 and completion 2023-05-09. Later filings are settlement evidence only, never ranking inputs.'
        proof['raw_row_sha256']=digest(row);sec.setdefault('corporate_action_evidence',[]).append(proof)
        audits.append({'symbol':symbol,'ex_date':day,'before_row':before,'after_row':deepcopy(row),
            'before_row_sha256':digest(before),'after_row_sha256':digest(row),'evidence':proof,'explanation':explanation})
    # Exhaustive allowed-difference check, including technical data and prices.
    restored=deepcopy(data)
    for a in audits:
        sec=restored['securities'][a['symbol']]
        sec['dividend']=[a['before_row'] if r['ex_date']==a['ex_date'] else r for r in sec['dividend']]
        sec.pop('corporate_action_evidence')
    assert restored==original
    lineage={'source_files':sources,'records':audits,'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'input_payload_sha256':original['payload_sha256'],'ranking_and_price_inputs_changed':False,
        'authorization':'Standing source-bound repair grant; user parameter search request; preserve original inputs and all failures.'}
    data['source_lineage']['parameter_search_settlement_amendment_v2']=lineage
    data['payload_sha256']=digest({k:v for k,v in data.items() if k!='payload_sha256'})
    write_gzip_json(output,data)
    atomic_write_json(receipt,{'status':'SOURCE_BOUND_SETTLEMENT_REPAIRED','output_payload_sha256':data['payload_sha256'],
        'output_file_sha256':hashlib.sha256(output.read_bytes()).hexdigest(),**lineage})
    print(data['payload_sha256'],flush=True)


if __name__=='__main__':apply()
