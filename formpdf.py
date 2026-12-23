"""把一筆客戶基本資料表輸出成 PDF（一位客戶一個檔）。

中文字型用系統的「文泉驛正黑」（Dockerfile 會安裝 fonts-wqy-zenhei）。找不到字型時回傳 None，由呼叫端回報錯誤。
"""
import io
import os

FONT_PATHS = ["/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"]
_font = None


def font_name():
    global _font
    if _font is None:
        _font = ""
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            for p in FONT_PATHS:
                if os.path.isfile(p):
                    pdfmetrics.registerFont(TTFont("LincoCJK", p, subfontIndex=0))
                    _font = "LincoCJK"
                    break
        except Exception as e:
            print("pdf font failed:", type(e).__name__, e)
    return _font


def build(form, company="百鮮企業有限公司"):
    """form：資料庫裡的一筆（已含 id、at）。回傳 PDF bytes；沒有字型時回傳 None。"""
    fn = font_name()
    if not fn:
        return None
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    base = ParagraphStyle("b", fontName=fn, fontSize=10.5, leading=15, wordWrap="CJK")
    lab = ParagraphStyle("l", parent=base, textColor=colors.HexColor("#333333"))
    title = ParagraphStyle("t", parent=base, fontSize=17, leading=24, alignment=1)
    small = ParagraphStyle("s", parent=base, fontSize=9, leading=13, textColor=colors.HexColor("#555555"))

    def P(text, st=base):
        return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), st)

    g = lambda k: form.get(k, "") or ""
    cat = g("category") + ("｜" + g("catDetail") if g("catDetail") else "")
    # 每列：一組（標籤, 值）佔整列，或兩組各佔半列
    rows = [
        [("客戶名稱（中文）", g("name")), ("客戶編號", g("custNo"))],
        [("客戶分類", cat)],
        [("發票抬頭", g("invoiceTitle"))],
        [("統一編號", g("taxId")), ("負責人", g("owner"))],
        [("公司電話", g("tel")), ("傳真", g("fax"))],
        [("營利登記地址", g("regAddr"))],
        [("發票／帳單寄送地址", g("billAddr"))],
        [("送貨地址", g("shipAddr"))],
        [("收貨電話", g("shipTel"))],
        [("每月結帳日期", g("closeDay")), ("每月匯款日期", g("payDay"))],
        [("匯款銀行帳號", g("bankAcct"))],
        [("公司網址", g("website")), ("E-mail", g("email"))],
        [("設立日期", g("founded")), ("資本額", g("capital"))],
        [("1. 聯絡人", g("c1Name")), ("職稱", g("c1Title"))],
        [("連絡電話", g("c1Tel")), ("手機", g("c1Mobile"))],
        [("LINE ID", g("c1Line")), ("E-mail", g("c1Email"))],
        [("2. 帳款／財務人員", g("c2Name")), ("職稱", g("c2Title"))],
        [("連絡電話", g("c2Tel")), ("E-mail", g("c2Email"))],
        [("百鮮業務窗口", g("sales"))],
        [("備註", g("remark"))],
    ]
    W = [32 * mm, 55 * mm, 28 * mm, 59 * mm]
    data, style = [], [
        ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#555555")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    for i, r in enumerate(rows):
        style.append(("BACKGROUND", (0, i), (0, i), colors.HexColor("#f0f0f0")))
        if len(r) == 1:
            data.append([P(r[0][0], lab), P(r[0][1]), "", ""])
            style.append(("SPAN", (1, i), (3, i)))
        else:
            data.append([P(r[0][0], lab), P(r[0][1]), P(r[1][0], lab), P(r[1][1])])
            style.append(("BACKGROUND", (2, i), (2, i), colors.HexColor("#f0f0f0")))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=14 * mm, title="客戶基本資料表 " + g("name"), author=company)
    sign = Table([[P("客戶簽章（發票章）：", lab), ""]], colWidths=[50 * mm, 124 * mm], rowHeights=[30 * mm])
    sign.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#555555")),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 6)]))
    story = [
        P(company + "　客戶基本資料表", title), Spacer(1, 4 * mm),
        P("送出編號：%s　　填寫時間：%s（客戶線上填寫）" % (form.get("id", ""), form.get("at", "")), small), Spacer(1, 2 * mm),
        Table(data, colWidths=W, style=TableStyle(style)), Spacer(1, 5 * mm), sign, Spacer(1, 3 * mm),
        P("%s　電話 (02)2603-9933　傳真 (02)2603-1613　service@linco-food.com.tw" % company, small),
    ]
    doc.build(story)
    return buf.getvalue()
