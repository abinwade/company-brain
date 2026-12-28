"""30-question holdout test for Company Brain, written before the fix (default extractive mode, no API key).
Run from the repo root:  python3 evals/company_brain_holdout.py
Pass rule, answerable: the main answer text contains every expected fact AND the top source is the right document.
Pass rule, not in documents: the app says it has no confident answer."""
import csv, os, sys
sys.path.insert(0, os.getcwd()); os.environ.pop("ANTHROPIC_API_KEY", None)
from brain.qa import ask
A=[ # question, expected facts, source file
("Who won the 1994 World Cup?",["Brazil","3–2 on penalties"],"09-"),
("What was the final score in 2010?",["1–0"],"05-"),
("Who won the Golden Boot in 2014?",["James Rodríguez"],"04-"),
("Who was the runner-up in 2018?",["Croatia"],"03-"),
("Who was named best young player in 1998?",["Michael Owen"],"08-"),
("How many stadiums were used in 2006?",["12"],"06-"),
("Where was the 1990 World Cup held?",["Italy"],"10-"),
("Who won the Golden Ball in 2026?",["Rodri"],"01-"),
("Who scored the winning goal in the 2026 final?",["Ferran Torres"],"01-"),
("Who scored the winning goal in the 2010 final?",["Iniesta"],"05-"),
("Which stadium hosted the 2014 final?",["Maracanã"],"04-"),
("Who was the referee of the 2010 final?",["Howard Webb"],"05-"),
("Why was David Beckham sent off?",["Simeone"],"08-"),
("Which African team first reached a World Cup semi-final?",["Morocco"],"02-"),
("Who knocked Brazil out of the 2006 World Cup?",["France"],"06-"),
("What injury did Neymar suffer?",["fractured vertebra"],"04-"),
("Which country eliminated Italy in the 2002 Round of 16?",["South Korea"],"07-"),
("What led to the founding of Major League Soccer?",["1994","MLS"],"09-"),
("Which item is low on stock at Warehouse South?",["Pallet Wrap"],"demo-warehouse-b"),
("Which zone does Warehouse North serve?",["northern zone"],"demo-warehouse-a"),
("What happens when stock falls below the threshold?",["reorder alert"],"demo-warehouse-a"),
("What weight of shipment requires a signature?",["10kg"],"demo-policy"),
]
N=["What is the parental leave policy?","Who manages Warehouse North?","How much does shipping cost to Mumbai?",
"What are the office working hours?","Who won the 2016 Olympics football final?","What is the password reset process?",
"When does the contract with our supplier expire?","How many employees work in the ops team?"]
rows=[]
for q,exp,src in A:
    r=ask(q); main=r["answer"].split("Related sections:")[0]; c=r["citations"]; top=c[0]["source_path"].split("/")[-1] if c else ""
    refused="Nothing in the knowledge base" in main or "couldn't find" in main
    ok=all(e.lower() in main.lower() for e in exp) and top.startswith(src) and not refused
    in5=any(x["source_path"].split("/")[-1].startswith(src) for x in c)
    rows.append(["answerable",q,"; ".join(exp),"pass" if ok else ("refused" if refused else "wrong answer"),top,c[0]["title"] if c else "",c[0]["score"] if c else 0,in5])
for q in N:
    r=ask(q); m=r["answer"]; c=r["citations"]
    ok="Nothing in the knowledge base" in m or "couldn't find" in m
    rows.append(["not in documents",q,"should say it doesn't know","pass" if ok else "wrong answer",c[0]["source_path"].split("/")[-1] if c else "",c[0]["title"] if c else "",c[0]["score"] if c else 0,""])
with open("company_brain_holdout_results.csv","w",newline="",encoding="utf-8-sig") as f:
    w=csv.writer(f); w.writerow(["type","question","expected","result","top source","section","score","right document in top 5"]); w.writerows(rows)
p=lambda t:(sum(r[3]=="pass" for r in rows if r[0]==t),sum(r[0]==t for r in rows))
print("Answerable %d/%d"%p("answerable")," Not in documents %d/%d"%p("not in documents")," Total %d/%d"%(sum(r[3]=="pass" for r in rows),len(rows)))
print("Right document in top 5:",sum(r[7] is True for r in rows),"/",len(A))
for r in rows:
    if r[3]!="pass": print(r)
