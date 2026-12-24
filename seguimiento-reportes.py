import base64
import hashlib
import re
import unicodedata
from datetime import date, datetime
from io import BytesIO, StringIO
from xml.sax.saxutils import escape
import pandas as pd
import plotly.express as px
import requests
import streamlit as st

st.set_page_config(page_title='Seguimiento de Colaboradores', page_icon='📊', layout='wide', initial_sidebar_state='collapsed')
st.title('📊 Seguimiento de Colaboradores')
USER, REPO, BRANCH = 'suyai-d', 'reportes-seguridad-db', 'main'
AUTO, MANUAL = 'registro_actividad.csv', 'registro_personalizado.csv'
try:
    TOKEN = st.secrets.get('GITHUB_TOKEN', None)
except Exception:
    TOKEN = None
API = f'https://api.github.com/repos/{USER}/{REPO}/contents/'
HEADERS = {'Accept':'application/vnd.github+json', 'User-Agent':'streamlit-seguimiento'}
if TOKEN:
    HEADERS['Authorization'] = f'Bearer {TOKEN}'


def read_repo(filename):
    try:
        response = requests.get(API + requests.utils.quote(filename), headers=HEADERS, params={'ref':BRANCH}, timeout=25)
        if response.status_code == 404:
            return pd.DataFrame(), None, None
        response.raise_for_status()
        blob = response.json()
        content = base64.b64decode(blob['content']).decode('utf-8-sig')
        return (pd.read_csv(StringIO(content), dtype=str, keep_default_na=False) if content.strip() else pd.DataFrame()), blob['sha'], None
    except Exception as exc:
        return pd.DataFrame(), None, str(exc)


def fingerprint(row):
    return hashlib.sha256(repr(tuple(str(v) for v in row.tolist())).encode()).hexdigest()


def write_change(filename, action, index=None, signature=None, changes=None):
    if not TOKEN:
        return False, 'Falta GITHUB_TOKEN en los Secrets.'
    data, sha, error = read_repo(filename)
    if error:
        return False, error
    if action in ('edit', 'delete'):
        if index is None or index < 0 or index >= len(data) or fingerprint(data.iloc[index]) != signature:
            return False, 'El registro cambió. Actualizá antes de guardar.'
        if action == 'delete':
            data = data.drop(index=index).reset_index(drop=True)
        else:
            for col, value in changes.items():
                data.at[index, col] = str(value)
    elif action == 'add':
        if len(data.columns) == 0:
            data = pd.DataFrame(columns=list(changes))
        for col in changes:
            if col not in data.columns:
                data[col] = ''
        data = pd.concat([data, pd.DataFrame([changes])], ignore_index=True)
    else:
        return False, 'Operación desconocida.'
    payload = {'message':f'Seguimiento {action}: {filename} {datetime.now():%Y-%m-%d %H:%M}', 'branch':BRANCH,
               'content':base64.b64encode(data.to_csv(index=False).encode('utf-8-sig')).decode()}
    if sha:
        payload['sha'] = sha
    try:
        response = requests.put(API + requests.utils.quote(filename), headers=HEADERS, json=payload, timeout=30)
        if response.status_code not in (200,201):
            return False, f'GitHub ({response.status_code}): {response.text[:200]}'
        return True, 'Cambio guardado en GitHub.'
    except Exception as exc:
        return False, str(exc)


def result(value):
    ok, msg = value
    if ok:
        st.success(msg)
        st.rerun()
    st.error(msg)


def col(data, name):
    return data[name].astype(str) if name in data else pd.Series('', index=data.index, dtype=str)


def classify(action):
    text = str(action).lower()
    for term, label in [('crack', 'Crack del Campo'),('checklist','Checklist'),('cierre','Cierre de campaña'),('auditor','Auditoría de cosecha'),('picado','Calidad de picado'),('smartfarm','SmartFarm'),('360','Reporte 360')]:
        if term in text:
            return label
    return 'Reporte'


def public_action(action, export):
    if not export:
        return str(action)
    label = classify(action)
    return label if label == 'Crack del Campo' else f'Reporte: {label}' if label != 'Reporte' else 'Reporte'


def advisor_maps(users):
    if 'usuarios' not in users.columns:
        return {}, {}
    full_col = 'Nombre Completo' if 'Nombre Completo' in users.columns else 'nombre'
    by_id, by_name = {}, {}
    for _, row in users.iterrows():
        uid = str(row.get('usuarios', '')).strip()
        full = str(row.get(full_col, '')).strip()
        if not full or full.lower() == 'nan':
            full = str(row.get('nombre', '')).strip()
        if not uid or not full:
            continue
        by_id[uid] = full
        for candidate in (full, str(row.get('nombre', ''))):
            key = normalize(candidate)
            if key:
                by_name[key] = (uid, full)
    return by_id, by_name


def unify(auto, manual, users):
    mapping, _ = advisor_maps(users)
    pieces = []
    for origin, raw in [('Automático',auto), ('Manual',manual)]:
        if raw.empty:
            continue
        manual_flag = origin == 'Manual'
        out = pd.DataFrame(index=raw.index)
        if manual_flag:
            out['fecha'] = pd.to_datetime(col(raw,'fecha'), format='%d/%m/%Y', errors='coerce')
        else:
            out['fecha'] = pd.to_datetime(col(raw,'fecha_hora'), errors='coerce', utc=True).dt.tz_convert('America/Argentina/Cordoba').dt.tz_localize(None)
        out['usuario'] = col(raw,'usuario_x' if manual_flag else 'usuario')
        out['colaborador'] = out['usuario'].map(mapping).fillna(out['usuario'])
        out['cliente'] = col(raw,'razon_social' if manual_flag else 'cliente').str.strip().replace('', 'No especificado')
        out['accion'] = col(raw,'registro' if manual_flag else 'accion')
        out['observaciones'] = col(raw,'observaciones')
        out['origen'] = origin
        out['horas'] = pd.to_numeric(col(raw,'tiempo'), errors='coerce')
        out.loc[out.horas < 0,'horas'] = float('nan')
        pieces.append(out)
    if not pieces:
        return pd.DataFrame(columns=['fecha','usuario','colaborador','cliente','accion','observaciones','origen','horas','exportacion','reporte','categoria'])
    df = pd.concat(pieces, ignore_index=True)
    df['exportacion'] = df.origen.eq('Automático') & df.accion.str.contains(r'export[oó]|descarg[oó]|descarga|exportaci[oó]n|download|gener[oó].*pdf|generaci[oó]n.*reporte',case=False,na=False,regex=True)
    df.loc[df.exportacion,'horas'] = 10/60
    df['reporte'] = df.exportacion | (df.origen.eq('Manual') & df.accion.str.contains('reporte|informe',case=False,na=False))
    df['categoria'] = 'Proactivo'
    return df


def normalize(text):
    text = unicodedata.normalize('NFKD', str(text)).encode('ascii','ignore').decode().upper()
    return re.sub(r'\s+', ' ', re.sub(r'[^A-Z0-9]+',' ',text)).strip()


def reactive_excel(upload, users):
    # Read only Ticket Export. The workbook is not stored or committed to GitHub.
    raw = pd.read_excel(upload, sheet_name='Ticket Export', engine='openpyxl', dtype={'Ticket Number':str})
    raw.columns = [str(c).strip() for c in raw.columns]
    required = ['Title','Assigned Advisor','Misc','Created Date','Customer Organization Name']
    missing = [c for c in required if c not in raw.columns]
    if missing:
        raise ValueError('Faltan columnas: ' + ', '.join(missing))
    out = pd.DataFrame(index=raw.index)
    out['fecha'] = pd.to_datetime(raw['Created Date'],errors='coerce',utc=True).dt.tz_convert('America/Argentina/Cordoba').dt.tz_localize(None)
    out['cliente'] = raw['Customer Organization Name'].fillna('').astype(str).str.strip()
    # Only split at the delimiter between support title and customer.
    out['accion'] = raw['Title'].fillna('').astype(str).str.split(r'\s+-\s+',n=1,regex=True).str[0].str.strip()
    original_advisors = raw['Assigned Advisor'].fillna('').astype(str).str.strip()
    _, names = advisor_maps(users)
    matches = original_advisors.map(lambda name: names.get(normalize(name)))
    out['colaborador'] = [match[1] if match else original for match, original in zip(matches, original_advisors)]
    out['usuario'] = [match[0] if match else '' for match in matches]
    out['asesor_sin_coincidencia'] = [bool(original) and match is None for original, match in zip(original_advisors, matches)]
    out['horas'] = pd.to_numeric(raw['Misc'].astype(str).str.replace(',','.',regex=False),errors='coerce')
    out.loc[out.horas < 0,'horas'] = float('nan')
    out['observaciones'] = raw['Resolution'].fillna('').astype(str) if 'Resolution' in raw else ''
    out['origen'] = 'Reactivo'
    out['exportacion'] = False
    out['reporte'] = False
    out['categoria'] = 'Reactivo'
    out['ticket'] = raw['Ticket Number'].astype(str) if 'Ticket Number' in raw else ''
    out = out.dropna(subset=['fecha'])
    if 'Ticket Number' in raw:
        out = out.drop_duplicates(subset=['ticket'])
    return out


def make_pdf(data, client, start, end):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=34, rightMargin=34, topMargin=38, bottomMargin=36)
    styles = getSampleStyleSheet()
    hours = data.horas.sum()
    proactive = data[data.categoria == 'Proactivo']
    reactive = data[data.categoria == 'Reactivo']
    story = [Paragraph('Resumen de cuenta del cliente',styles['Title']), Paragraph(escape(str(client)),styles['Heading2']),
             Paragraph(f'Período: {start:%d/%m/%Y} al {end:%d/%m/%Y}',styles['Normal']),Spacer(1,12),
             Paragraph(f'Actividades proactivas: {len(proactive)} | Soportes reactivos: {len(reactive)} | Horas registradas/estimadas: {hours:.2f}',styles['Normal']),
             Paragraph(f'Proactivo: {proactive.horas.sum():.2f} h | Reactivo: {reactive.horas.sum():.2f} h',styles['Normal']),Spacer(1,8),
             Paragraph('Cada exportación automática equivale a 10 minutos estimados. Los soportes reactivos usan las horas informadas en Misc.',styles['Italic'])]
    if data.horas.isna().any():
        story.append(Paragraph('Hay actividades sin duración informada; el total de horas es parcial.',styles['Italic']))
    story.append(Spacer(1,14))
    rows = [['Fecha','Asesor','Actividad','Categoría','Horas']]
    for _, r in data.sort_values('fecha').iterrows():
        rows.append([r.fecha.strftime('%d/%m/%Y'),Paragraph(escape(str(r.colaborador)),styles['BodyText']),
                     Paragraph(escape(str(r.accion)),styles['BodyText']),str(r.categoria),
                     '' if pd.isna(r.horas) else f'{r.horas:.2f}'])
    table = Table(rows,colWidths=[72,115,185,75,47],repeatRows=1,hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#17633e')),
                              ('TEXTCOLOR',(0,0),(-1,0),colors.white),('VALIGN',(0,0),(-1,-1),'TOP'),
                              ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#edf4ef')]),
                              ('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7)]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()

if st.sidebar.button('🔄 Actualizar datos',use_container_width=True):
    st.rerun()
files = {}
for name in [AUTO,MANUAL,'usuarios_permitidos.csv','Orgs CONCI.csv']:
    data, _, error = read_repo(name)
    if error:
        st.error(f'No se pudo leer {name}: {error}')
        st.stop()
    files[name] = data
users, orgs = files['usuarios_permitidos.csv'], files['Orgs CONCI.csv']
proactive = unify(files[AUTO],files[MANUAL],users)
clients = sorted(orgs['Organización'].dropna().astype(str).unique()) if 'Organización' in orgs else []
user_ids = sorted(users['usuarios'].dropna().astype(str).unique()) if 'usuarios' in users else []

tab_reg, tab_control, tab_client = st.tabs(['📝 Registro y edición','📊 Control y seguimiento','📄 Resumen de cuenta'])
with tab_reg:
    st.subheader('Registrar actividad manual')
    with st.form('new',clear_on_submit=True):
        a,b = st.columns(2)
        day = a.date_input('Fecha',date.today())
        client = a.selectbox('Cliente',clients) if clients else a.text_input('Cliente')
        user = a.selectbox('Usuario X',user_ids) if user_ids else a.text_input('Usuario X')
        activity = b.selectbox('Actividad',['Visita / Ensayo AA','Reporte 360','Reporte personalizado','Reunión / Capacitación individual'])
        hours = b.number_input('Horas dedicadas',min_value=0.0,value=1.0,step=0.5)
        notes = b.text_area('Observaciones')
        if st.form_submit_button('💾 Guardar actividad'):
            if not str(client).strip() or not str(user).strip():
                st.error('Completá cliente y colaborador.')
            else:
                result(write_change(MANUAL,'add',changes={'fecha':day.strftime('%d/%m/%Y'),'razon_social':client,'usuario_x':user,'registro':activity,'tiempo':hours,'observaciones':notes}))
    st.divider()
    st.subheader('Editar o eliminar un registro')
    origin = st.radio('Origen',['Manual','Automático'],horizontal=True)
    filename = MANUAL if origin == 'Manual' else AUTO
    source = files[filename]
    if source.empty:
        st.info('No hay registros.')
    else:
        query = st.text_input('Buscar registro')
        opts = list(source.index)
        if query:
            mask = source.astype(str).apply(lambda c: c.str.contains(query,case=False,regex=False,na=False)).any(axis=1)
            opts = list(source.index[mask])
        if opts:
            def label(i):
                r = source.loc[i]
                return f'Fila {i+2} | {str(r.get("fecha",r.get("fecha_hora","")))[:19]} | {str(r.get("razon_social",r.get("cliente","")))[:32]} | {str(r.get("registro",r.get("accion","")))[:45]}'
            idx = st.selectbox('Seleccionar',opts,format_func=label)
            selected = source.loc[idx]
            sig = fingerprint(selected)
            with st.form(f'edit_{filename}_{idx}'):
                changes = {}
                cols = st.columns(2)
                for i,c in enumerate(source.columns):
                    changes[c] = cols[i%2].text_input(c,value=str(selected[c]),key=f'{filename}_{idx}_{c}')
                if st.form_submit_button('💾 Guardar cambios'):
                    result(write_change(filename,'edit',idx,sig,changes))
            with st.expander('🗑️ Eliminar registro'):
                confirm = st.checkbox('Confirmo que deseo eliminar este registro',key=f'confirm_{filename}_{idx}')
                if st.button('Eliminar',disabled=not confirm):
                    result(write_change(filename,'delete',idx,sig))
        else:
            st.info('Sin coincidencias.')

with tab_control:
    st.subheader('Actividad y reportes proactivos')
    valid = proactive.dropna(subset=['fecha']).copy()
    if valid.empty:
        st.info('No hay actividades con fechas válidas.')
    else:
        mn,mx = valid.fecha.min().date(),valid.fecha.max().date()
        a,b,c = st.columns(3)
        period = a.date_input('Período',(mn,mx),min_value=mn,max_value=mx,key='control_dates')
        advisors = b.multiselect('Colaboradores',sorted(valid.colaborador.unique()),default=sorted(valid.colaborador.unique()))
        selected_clients = c.multiselect('Clientes',sorted(valid.cliente.unique()),default=sorted(valid.cliente.unique()))
        if len(period)==2:
            start,end=period
            d=valid[(valid.fecha.dt.date>=start)&(valid.fecha.dt.date<=end)&valid.colaborador.isin(advisors)&valid.cliente.isin(selected_clients)].copy()
            a,b,c,e=st.columns(4)
            a.metric('Exportaciones',int(d.exportacion.sum()))
            b.metric('Reportes',int(d.reporte.sum()))
            c.metric('Colaboradores activos',d.colaborador.nunique())
            e.metric('Actividades',len(d))
            st.caption('Cada exportación automática suma 10 minutos estimados. El soporte reactivo se incorpora al resumen de cuenta mediante Excel.')
            st.subheader('Exportaciones por mes')
            exports=d[d.exportacion].copy()
            if not exports.empty:
                exports['mes']=exports.fecha.dt.strftime('%Y-%m')
                monthly=exports.groupby('mes').size().reset_index(name='Exportaciones')
                st.plotly_chart(px.bar(monthly,x='mes',y='Exportaciones',text='Exportaciones'),use_container_width=True)
            else:
                st.info('Sin exportaciones en el período.')
            left,right=st.columns(2)
            with left:
                st.subheader('Actividad por colaborador')
                grouped=d.groupby(['colaborador','origen']).size().reset_index(name='Acciones')
                if not grouped.empty:
                    st.plotly_chart(px.bar(grouped,x='Acciones',y='colaborador',color='origen',orientation='h',barmode='stack'),use_container_width=True)
            with right:
                st.subheader('Reportes por colaborador y origen')
                grouped=d[d.reporte].groupby(['colaborador','origen']).size().reset_index(name='Reportes')
                if not grouped.empty:
                    st.plotly_chart(px.bar(grouped,x='Reportes',y='colaborador',color='origen',orientation='h',barmode='stack'),use_container_width=True)
            st.subheader('Tipos de reportes')
            reports=d[d.reporte].copy()
            if not reports.empty:
                reports['tipo']=reports.accion.map(classify)
                grouped=reports.groupby(['tipo','origen']).size().reset_index(name='Cantidad')
                st.plotly_chart(px.bar(grouped,x='tipo',y='Cantidad',color='origen',barmode='group'),use_container_width=True)
                st.dataframe(grouped,hide_index=True,use_container_width=True)
            st.subheader('Historial')
            view=d.sort_values('fecha',ascending=False)[['fecha','colaborador','cliente','accion','origen','horas','observaciones']].copy()
            view['fecha']=view.fecha.dt.strftime('%d/%m/%Y')
            st.dataframe(view,hide_index=True,use_container_width=True)
        else:
            st.info('Seleccioná inicio y fin del período.')

with tab_client:
    st.subheader('Resumen de cuenta: soporte proactivo + reactivo')
    uploaded=st.file_uploader('Cargar Excel de tickets de soporte reactivo',type=['xlsx'],key='tickets')
    reactive=pd.DataFrame()
    if uploaded is not None:
        try:
            reactive=reactive_excel(uploaded,users)
            st.success(f'Excel leído: {len(reactive)} tickets válidos.')
            unmatched = sorted(reactive.loc[reactive['asesor_sin_coincidencia'], 'colaborador'].unique())
            if unmatched:
                st.warning('Asesores sin coincidencia en usuarios_permitidos.csv: ' + ', '.join(unmatched) + '. Se conservaron sus nombres originales.')
            if reactive.horas.isna().any():
                st.warning(f'{reactive.horas.isna().sum()} tickets tienen horas vacías o no numéricas en Misc.')
        except Exception as exc:
            st.error(f'No se pudo leer el Excel: {exc}')
    all_data=pd.concat([proactive,reactive],ignore_index=True)
    all_data=all_data.dropna(subset=['fecha']).copy()
    if all_data.empty:
        st.info('No hay actividades para resumir.')
    else:
        all_data['cliente_normalizado']=all_data.cliente.map(normalize)
        options=sorted(set(all_data.cliente.astype(str)))
        selected=st.selectbox('Cuenta del cliente',options)
        # Exact normalized matching, no fuzzy matching to avoid mixing different clients.
        target=normalize(selected)
        matching=all_data[all_data.cliente_normalizado==target].copy()
        if uploaded is not None and not reactive.empty:
            st.caption('El cliente se vincula por nombre normalizado (mayúsculas, acentos y espacios). Si aparece duplicado con otro nombre, revisá la razón social en los datos de origen.')
        mn,mx=matching.fecha.min().date(),matching.fecha.max().date()
        period=st.date_input('Período del resumen',(mn,mx),min_value=mn,max_value=mx,key='client_dates')
        if len(period)==2:
            start,end=period
            detail=matching[(matching.fecha.dt.date>=start)&(matching.fecha.dt.date<=end)].copy()
            detail['accion']=detail.apply(lambda r: public_action(r.accion,r.exportacion) if r.categoria=='Proactivo' else r.accion,axis=1)
            pro=detail[detail.categoria=='Proactivo']
            rea=detail[detail.categoria=='Reactivo']
            a,b,c,d=st.columns(4)
            a.metric('Actividades proactivas',len(pro))
            b.metric('Soportes reactivos',len(rea))
            c.metric('Horas proactivas',f'{pro.horas.sum():.2f} h')
            d.metric('Horas reactivas',f'{rea.horas.sum():.2f} h')
            st.metric('Tiempo total dedicado',f'{detail.horas.sum():.2f} h')
            if detail.horas.isna().any():
                st.warning('Hay actividades sin horas informadas: el total es parcial.')
            st.caption('Exportaciones automáticas: 10 minutos estimados cada una. Soporte reactivo: horas de Misc. No se modifica el repositorio con el Excel cargado.')
            st.subheader('Detalle de acciones')
            view=detail.sort_values('fecha')[['fecha','colaborador','accion','categoria','horas','observaciones']].copy()
            view['fecha']=view.fecha.dt.strftime('%d/%m/%Y')
            view=view.rename(columns={'fecha':'Fecha','colaborador':'Asesor','accion':'Actividad','categoria':'Tipo de soporte','horas':'Horas','observaciones':'Detalle'})
            st.dataframe(view,hide_index=True,use_container_width=True)
            if not detail.dropna(subset=['horas']).empty:
                grouped=detail.dropna(subset=['horas']).groupby(['colaborador','categoria'],as_index=False).horas.sum()
                st.plotly_chart(px.bar(grouped,x='horas',y='colaborador',color='categoria',orientation='h',labels={'horas':'Horas','colaborador':'Asesor','categoria':'Tipo de soporte'}),use_container_width=True)
            safe=re.sub(r'[^A-Za-z0-9_-]+','_',selected)[:50]
            st.download_button('⬇️ Descargar detalle CSV',view.to_csv(index=False).encode('utf-8-sig'),file_name=f'cuenta_{safe}.csv',mime='text/csv')
            if not detail.empty:
                try:
                    st.download_button('📄 Descargar resumen PDF',make_pdf(detail,selected,start,end),file_name=f'resumen_{safe}.pdf',mime='application/pdf')
                except ImportError:
                    st.error('Agregá reportlab a requirements.txt para generar el PDF.')
        else:
            st.info('Seleccioná inicio y fin del período.')
