import base64
import hashlib
from datetime import datetime, date
from io import StringIO, BytesIO
import pandas as pd
import plotly.express as px
import requests
import streamlit as st

st.set_page_config(page_title='Seguimiento de Colaboradores', page_icon='📊', layout='wide', initial_sidebar_state='collapsed')
st.title('📊 Seguimiento de Colaboradores')
st.caption('Actividad del equipo, reportes entregados y seguimiento de cuentas de clientes')
USER, REPO, BRANCH = 'suyai-d', 'reportes-seguridad-db', 'main'
AUTO_FILE, MANUAL_FILE = 'registro_actividad.csv', 'registro_personalizado.csv'
try:
    TOKEN = st.secrets.get('GITHUB_TOKEN', None)
except Exception:
    TOKEN = None
API = f'https://api.github.com/repos/{USER}/{REPO}/contents/'
HEADERS = {'Accept': 'application/vnd.github+json', 'User-Agent': 'seguimiento-streamlit'}
if TOKEN:
    HEADERS['Authorization'] = f'Bearer {TOKEN}'


def read_repo(filename):
    """Read the exact GitHub blob and its SHA. Never silently overwrite on read errors."""
    try:
        r = requests.get(API + filename, headers=HEADERS, params={'ref': BRANCH}, timeout=20)
        if r.status_code == 404:
            return pd.DataFrame(), None, None
        r.raise_for_status()
        obj = r.json()
        text = base64.b64decode(obj['content']).decode('utf-8-sig')
        return (pd.read_csv(StringIO(text), dtype=str, keep_default_na=False) if text.strip() else pd.DataFrame(), obj['sha'], None)
    except Exception as exc:
        return pd.DataFrame(), None, str(exc)


def fingerprint(row):
    return hashlib.sha256(repr(tuple(str(x) for x in row.tolist())).encode('utf-8')).hexdigest()


def write_change(filename, action, index=None, original_hash=None, changes=None):
    if not TOKEN:
        return False, 'Falta GITHUB_TOKEN en los Secrets de Streamlit.'
    df, sha, error = read_repo(filename)
    if error:
        return False, f'No se pudo leer el archivo: {error}'
    if action in ('edit', 'delete'):
        if index is None or index >= len(df) or index < 0 or fingerprint(df.iloc[index]) != original_hash:
            return False, 'El registro cambió desde que lo seleccionaste. Actualizá la página y volvé a intentar.'
        if action == 'delete':
            df = df.drop(index=index).reset_index(drop=True)
        else:
            for col, value in changes.items():
                if col not in df.columns:
                    df[col] = ''
                df.at[index, col] = str(value)
    elif action == 'add':
        if df.empty and not len(df.columns):
            df = pd.DataFrame(columns=list(changes))
        for col in changes:
            if col not in df.columns:
                df[col] = ''
        df = pd.concat([df, pd.DataFrame([changes])], ignore_index=True)
    else:
        return False, 'Operación desconocida.'
    payload = {'message': f'Seguimiento: {action} {filename} {datetime.now():%Y-%m-%d %H:%M}',
               'branch': BRANCH, 'content': base64.b64encode(df.to_csv(index=False).encode('utf-8-sig')).decode('ascii')}
    if sha:
        payload['sha'] = sha
    try:
        r = requests.put(API + filename, headers=HEADERS, json=payload, timeout=30)
        if r.status_code not in (200, 201):
            return False, f'GitHub rechazó el cambio ({r.status_code}): {r.text[:250]}'
        return True, 'Cambio guardado correctamente en GitHub.'
    except Exception as exc:
        return False, str(exc)


def date_series(series, manual=False):
    if manual:
        return pd.to_datetime(series, format='%d/%m/%Y', errors='coerce')
    return pd.to_datetime(series, errors='coerce', utc=True).dt.tz_convert('America/Argentina/Cordoba').dt.tz_localize(None)


def unify(auto, manual, users):
    mapping = {}
    if {'usuarios', 'nombre'}.issubset(users.columns):
        mapping = dict(zip(users['usuarios'].astype(str), users['nombre'].astype(str)))
    parts = []
    for origin, raw, manual_flag in [('Automático', auto, False), ('Manual', manual, True)]:
        if raw.empty:
            continue
        d = raw.copy()
        def field(name):
            return d[name].astype(str) if name in d else pd.Series([''] * len(d), index=d.index)
        result = pd.DataFrame(index=d.index)
        result['fecha_hora'] = date_series(field('fecha' if manual_flag else 'fecha_hora'), manual_flag)
        result['usuario'] = field('usuario_x' if manual_flag else 'usuario')
        result['colaborador'] = result['usuario'].map(mapping).fillna(result['usuario'])
        result['cliente'] = field('razon_social' if manual_flag else 'cliente').str.strip().replace('', 'No especificado')
        result['accion'] = field('registro' if manual_flag else 'accion')
        result['origen'] = origin
        result['observaciones'] = field('observaciones')
        result['horas'] = pd.to_numeric(field('tiempo'), errors='coerce').where(lambda x: x >= 0)
        result['archivo'] = MANUAL_FILE if manual_flag else AUTO_FILE
        result['fila'] = d.index
        parts.append(result)
    if not parts:
        return pd.DataFrame(columns=['fecha_hora','usuario','colaborador','cliente','accion','origen','observaciones','horas','archivo','fila','exportacion','reporte'])
    out = pd.concat(parts, ignore_index=True)
    # A generated automatic report requires an explicit export/download action.
    out['exportacion'] = (out['origen'].eq('Automático') & out['accion'].str.contains(r'export[oó]|descarg[oó]|descarga|exportaci[oó]n|download|gener[oó].*pdf|generaci[oó]n.*reporte', case=False, na=False, regex=True))
    # Cada exportación automática representa 10 minutos de dedicación al cliente.
    out.loc[out['exportacion'], 'horas'] = 10 / 60
    out['reporte'] = out['exportacion'] | (out['origen'].eq('Manual') & out['accion'].str.contains(r'reporte|informe', case=False, na=False))
    return out


def classify(action):
    a = str(action).lower()
    for keyword, label in [('checklist', 'Checklist'), ('cierre', 'Cierre de campaña'), ('auditor', 'Auditoría'), ('picado', 'Calidad de picado'), ('smartfarm', 'SmartFarm'), ('360', 'Reporte 360'), ('ensayo', 'Ensayo / visita'), ('visita', 'Ensayo / visita'), ('capacit', 'Capacitación'), ('reuni', 'Reunión')]:
        if keyword in a:
            return label
    return 'Otros reportes / actividades'


def show_result(result):
    ok, message = result
    if ok:
        st.success(message)
        st.rerun()
    else:
        st.error(message)


def accion_cliente(accion, exportacion):
    if not exportacion:
        return str(accion)
    texto = str(accion).lower()
    if 'crack' in texto:
        return 'Crack del Campo'
    return 'Reporte: ' + classify(accion) if classify(accion) != 'Otros reportes / actividades' else 'Reporte'


def pdf_cliente(data, cliente, inicio, fin):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=42, bottomMargin=40)
    styles = getSampleStyleSheet()
    story = [Paragraph('Resumen de cuenta del cliente', styles['Title']), Paragraph(escape(cliente), styles['Heading2']),
             Paragraph(f'Período: {inicio:%d/%m/%Y} al {fin:%d/%m/%Y}', styles['Normal']), Spacer(1, 14)]
    hrs = data['horas'].sum()
    story.append(Paragraph(f'Actividades: {len(data)} | Reportes: {int(data.reporte.sum())} | Exportaciones automáticas: {int(data.exportacion.sum())} | Horas registradas: {hrs:.1f}', styles['Normal']))
    if data['horas'].isna().any():
        story.append(Paragraph('Las horas no informadas no se incluyen en el total.', styles['Italic']))
    story.append(Spacer(1, 16))
    rows = [['Fecha', 'Colaborador', 'Actividad', 'Origen', 'Horas']]
    for _, r in data.sort_values('fecha_hora').iterrows():
        rows.append([str(r.fecha_hora.strftime('%d/%m/%Y') if pd.notna(r.fecha_hora) else ''),
                     Paragraph(escape(str(r.colaborador)), styles['BodyText']),
                     Paragraph(escape(str(r.accion_cliente)), styles['BodyText']), str(r.origen),
                     '' if pd.isna(r.horas) else f'{r.horas:.1f}'])
    table = Table(rows, colWidths=[72, 120, 190, 75, 42], repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#17633e')),
                               ('TEXTCOLOR',(0,0),(-1,0),colors.white), ('VALIGN',(0,0),(-1,-1),'TOP'),
                               ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#eef5f0')]),
                               ('BOTTOMPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),7),
                               ('LINEBELOW',(0,0),(-1,0),0.6,colors.grey)]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()

if st.sidebar.button('🔄 Actualizar datos', use_container_width=True):
    st.rerun()
raw = {}
errors = []
for filename in [AUTO_FILE, MANUAL_FILE, 'usuarios_permitidos.csv', 'Orgs CONCI.csv']:
    raw[filename], _, err = read_repo(filename)
    if err:
        errors.append(f'{filename}: {err}')
if errors:
    st.error('No se pudieron cargar todos los archivos. ' + ' | '.join(errors))
    st.stop()
auto, manual = raw[AUTO_FILE], raw[MANUAL_FILE]
users, orgs = raw['usuarios_permitidos.csv'], raw['Orgs CONCI.csv']
df = unify(auto, manual, users)
clientes_catalogo = sorted(set(orgs['Organización'].dropna().astype(str)) if 'Organización' in orgs else set())
usuarios_catalogo = sorted(set(users['usuarios'].dropna().astype(str)) if 'usuarios' in users else set())

registro_tab, tablero_tab, cuenta_tab = st.tabs(['📝 Registro y edición', '📊 Control y seguimiento', '📄 Resumen de cuenta'])
with registro_tab:
    st.subheader('Registrar actividad manual')
    with st.form('nuevo_registro', clear_on_submit=True):
        c1, c2 = st.columns(2)
        fecha = c1.date_input('Fecha', value=date.today())
        cliente = c1.selectbox('Cliente', clientes_catalogo) if clientes_catalogo else c1.text_input('Cliente')
        usuario = c1.selectbox('Colaborador (usuario X)', usuarios_catalogo) if usuarios_catalogo else c1.text_input('Colaborador (usuario X)')
        actividad = c2.selectbox('Actividad', ['Visita / Ensayo AA', 'Reporte 360', 'Reporte personalizado', 'Reunión / Capacitación individual'])
        horas = c2.number_input('Horas dedicadas', min_value=0.0, max_value=1000.0, value=1.0, step=0.5)
        observaciones = c2.text_area('Observaciones')
        if st.form_submit_button('💾 Guardar actividad', use_container_width=True):
            if not str(cliente).strip() or not str(usuario).strip():
                st.error('Completá el cliente y el colaborador.')
            else:
                show_result(write_change(MANUAL_FILE, 'add', changes={'fecha':fecha.strftime('%d/%m/%Y'), 'razon_social':cliente, 'usuario_x':usuario, 'registro':actividad, 'tiempo':horas, 'observaciones':observaciones}))

    st.divider()
    st.subheader('Editar o eliminar un registro')
    st.caption('Podés modificar registros manuales y automáticos. Los cambios se guardan directamente en los CSV del repositorio.')
    origen_edit = st.radio('Origen', ['Manual', 'Automático'], horizontal=True)
    filename = MANUAL_FILE if origen_edit == 'Manual' else AUTO_FILE
    source = raw[filename]
    if source.empty:
        st.info('No hay registros en este archivo.')
    else:
        search = st.text_input('Buscar por cliente, usuario o actividad', key='buscar_edicion')
        options = list(source.index)
        if search.strip():
            mask = source.astype(str).apply(lambda col: col.str.contains(search, case=False, regex=False, na=False)).any(axis=1)
            options = list(source.index[mask])
        if not options:
            st.info('No hay registros que coincidan con la búsqueda.')
        else:
            def label(i):
                r = source.loc[i]
                return f'Fila {i+2} | {str(r.get("fecha", r.get("fecha_hora", "")))[:19]} | {str(r.get("razon_social", r.get("cliente", "")))[:35]} | {str(r.get("registro", r.get("accion", "")))[:50]}'
            idx = st.selectbox('Seleccionar registro', options, format_func=label)
            selected = source.loc[idx]
            signature = fingerprint(selected)
            with st.form(f'editar_{filename}_{idx}'):
                st.caption('Se conservan todas las columnas originales. Modificá solamente los campos necesarios.')
                edits = {}
                columns = st.columns(2)
                for n, col in enumerate(source.columns):
                    edits[col] = columns[n % 2].text_input(col, value=str(selected[col]), key=f'field_{filename}_{idx}_{col}')
                if st.form_submit_button('💾 Guardar cambios', use_container_width=True):
                    show_result(write_change(filename, 'edit', idx, signature, edits))
            with st.expander('🗑️ Eliminar este registro'):
                confirm = st.checkbox('Confirmo que quiero eliminar este registro permanentemente', key=f'confirm_{filename}_{idx}')
                if st.button('Eliminar registro', disabled=not confirm, type='secondary'):
                    show_result(write_change(filename, 'delete', idx, signature))

with tablero_tab:
    st.subheader('Indicadores de actividad y reportes')
    valid = df.dropna(subset=['fecha_hora']).copy()
    if valid.empty:
        st.info('Todavía no hay registros con fechas válidas para analizar.')
    else:
        mind, maxd = valid.fecha_hora.min().date(), valid.fecha_hora.max().date()
        c1, c2, c3 = st.columns(3)
        dates = c1.date_input('Período', value=(mind, maxd), min_value=mind, max_value=maxd, key='periodo_tablero')
        collabs = c2.multiselect('Colaboradores', sorted(valid.colaborador.unique()), default=sorted(valid.colaborador.unique()))
        client_filter = c3.multiselect('Clientes', sorted(valid.cliente.unique()), default=sorted(valid.cliente.unique()))
        if len(dates) != 2:
            st.info('Seleccioná fecha de inicio y fin.')
            st.stop()
        start, end = dates
        filtered = valid[(valid.fecha_hora.dt.date >= start) & (valid.fecha_hora.dt.date <= end) & valid.colaborador.isin(collabs) & valid.cliente.isin(client_filter)].copy()
        k1, k2, k3, k4 = st.columns(4)
        k1.metric('Exportaciones a clientes', int(filtered.exportacion.sum()))
        k2.metric('Reportes registrados', int(filtered.reporte.sum()))
        k3.metric('Colaboradores activos', filtered.colaborador.nunique())
        k4.metric('Actividades totales', len(filtered))
        st.caption('Exportaciones: acciones automáticas que indican descarga, exportación o generación de PDF/reporte. Reportes: esas exportaciones más actividades manuales identificadas como reportes. Revisá las acciones reales para ajustar la clasificación.')
        filtered['mes'] = filtered.fecha_hora.dt.strftime('%Y-%m')
        ex = filtered[filtered.exportacion]
        st.subheader('📈 Exportaciones por mes')
        if ex.empty:
            st.info('No se detectaron exportaciones en el período.')
        else:
            monthly = ex.groupby('mes').size().reset_index(name='Exportaciones')
            st.plotly_chart(px.bar(monthly, x='mes', y='Exportaciones', text='Exportaciones', color_discrete_sequence=['#228b58']), use_container_width=True)
        left, right = st.columns(2)
        with left:
            st.subheader('Actividad por colaborador')
            counts = filtered.groupby(['colaborador', 'origen']).size().reset_index(name='Acciones')
            if not counts.empty:
                st.plotly_chart(px.bar(counts, x='Acciones', y='colaborador', color='origen', orientation='h', barmode='stack', color_discrete_map={'Manual':'#70ad47','Automático':'#1763a6'}), use_container_width=True)
        with right:
            st.subheader('Reportes por colaborador y origen')
            rep = filtered[filtered.reporte].groupby(['colaborador', 'origen']).size().reset_index(name='Reportes')
            if not rep.empty:
                st.plotly_chart(px.bar(rep, x='Reportes', y='colaborador', color='origen', orientation='h', barmode='stack', color_discrete_map={'Manual':'#70ad47','Automático':'#1763a6'}), use_container_width=True)
            else:
                st.info('No se detectaron reportes.')
        st.subheader('Tipos de reportes')
        rep_rows = filtered[filtered.reporte].copy()
        if not rep_rows.empty:
            rep_rows['tipo'] = rep_rows.accion.map(classify)
            grouped = rep_rows.groupby(['tipo','origen']).size().reset_index(name='Cantidad')
            st.plotly_chart(px.bar(grouped, x='tipo', y='Cantidad', color='origen', barmode='group', color_discrete_map={'Manual':'#70ad47','Automático':'#1763a6'}), use_container_width=True)
            st.dataframe(grouped, hide_index=True, use_container_width=True)
        st.subheader('Historial de actividades')
        historial = filtered.sort_values('fecha_hora', ascending=False)[['fecha_hora','colaborador','cliente','accion','origen','horas','observaciones']].copy()
        historial['fecha_hora'] = historial['fecha_hora'].dt.strftime('%d/%m/%Y')
        historial = historial.rename(columns={'fecha_hora': 'Fecha'})
        st.dataframe(historial, hide_index=True, use_container_width=True)

with cuenta_tab:
    st.subheader('📄 Resumen de cuenta del cliente')
    valid = df.dropna(subset=['fecha_hora']).copy()
    if valid.empty:
        st.info('No hay actividades disponibles.')
    else:
        customers = sorted(valid.cliente.unique())
        customer = st.selectbox('Cliente', customers)
        mind, maxd = valid.fecha_hora.min().date(), valid.fecha_hora.max().date()
        dates = st.date_input('Período del resumen', value=(mind, maxd), min_value=mind, max_value=maxd, key='periodo_cuenta')
        if len(dates) == 2:
            start, end = dates
            detail = valid[(valid.cliente == customer) & (valid.fecha_hora.dt.date >= start) & (valid.fecha_hora.dt.date <= end)].copy()
            a, b, c, d = st.columns(4)
            a.metric('Actividades', len(detail))
            b.metric('Reportes', int(detail.reporte.sum()))
            c.metric('Exportaciones', int(detail.exportacion.sum()))
            d.metric('Horas registradas', f'{detail.horas.sum():.1f} h')
            if detail.horas.isna().any():
                st.warning(f'{detail.horas.isna().sum()} actividades no tienen duración informada. El total de horas es parcial.')
            st.subheader('Actividades realizadas')
            detail['accion_cliente'] = detail.apply(lambda r: accion_cliente(r['accion'], r['exportacion']), axis=1)
            detail_view = detail.sort_values('fecha_hora')[['fecha_hora','colaborador','accion_cliente','origen','horas','observaciones']].copy()
            detail_view['fecha_hora'] = detail_view['fecha_hora'].dt.strftime('%d/%m/%Y')
            detail_view = detail_view.rename(columns={'fecha_hora': 'Fecha', 'accion_cliente': 'Actividad'})
            st.dataframe(detail_view, hide_index=True, use_container_width=True)
            st.subheader('Tiempo por actividad y colaborador')
            known = detail.dropna(subset=['horas'])
            if not known.empty:
                known = known.copy()
                known['actividad'] = known.apply(lambda r: accion_cliente(r['accion'], r['exportacion']), axis=1)
                hours = known.groupby(['colaborador','actividad'], as_index=False)['horas'].sum()
                st.plotly_chart(px.bar(hours, x='horas', y='colaborador', color='actividad', orientation='h', labels={'horas':'Horas registradas'}), use_container_width=True)
            safe_name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in customer)[:50]
            st.download_button('⬇️ Descargar detalle CSV', detail_view.to_csv(index=False).encode('utf-8-sig'), file_name=f'cuenta_{safe_name}.csv', mime='text/csv')
            if not detail.empty:
                try:
                    st.download_button('📄 Descargar resumen PDF', pdf_cliente(detail, customer, start, end), file_name=f'resumen_{safe_name}.pdf', mime='application/pdf')
                except ImportError:
                    st.warning('Para descargar PDF, agregá reportlab a requirements.txt.')
        else:
            st.info('Seleccioná fecha de inicio y fin.')
