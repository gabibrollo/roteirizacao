"""Página web (Streamlit) para otimizar a ordem de visita e ver a rota no mapa.

Aqui fica só a tela; os cálculos estão em rota_otimizada.py.
Para abrir: .venv\\Scripts\\python.exe -m streamlit run app.py --server.address localhost

O Streamlit roda este arquivo inteiro de novo a cada interação. Por isso o
resultado fica em st.session_state: sem isso, o mapa sumiria no clique seguinte.
"""

import math

import streamlit as st

from mapa_minimo import ENDERECOS, ler_chave
from rota_otimizada import RotaImpossivel, calcular_rota, criar_mapa, formatar

PERFIS = {
    "Carro": "driving-car",
    "Caminhão": "driving-hgv",
    "Bicicleta": "cycling-regular",
    "A pé": "foot-walking",
}


def obter_chave():
    """Procura a chave no .env (local) e depois no st.secrets (deploy)."""
    chave = ler_chave()
    if chave:
        return chave
    try:
        return st.secrets["ORS_API_KEY"]
    except (KeyError, FileNotFoundError):
        return None


def mostrar_descartados(fora):
    if fora:
        linhas = "\n".join(f"- {endereco} ({motivo})" for endereco, motivo in fora)
        st.warning(f"Ficaram fora da rota:\n{linhas}")


def mostrar_resultado(resultado):
    mostrar_descartados(resultado["fora"])
    aproximados = [p["endereco"] for p in resultado["paradas"] if p["aproximado"]]
    if aproximados:
        linhas = "\n".join(f"- {endereco}" for endereco in aproximados)
        st.warning(f"Posição aproximada (só achei a rua ou região), confira no mapa:\n{linhas}")
    if not resultado["por_ruas"]:
        st.warning(
            "Não consegui o traçado por ruas, então o mapa mostra linhas retas. "
            f"Os totais continuam válidos. Detalhe: {resultado['erro_tracado']}"
        )

    km, tempo = formatar(resultado["rota"]["metros"], resultado["rota"]["segundos"])
    coluna_mapa, coluna_resumo = st.columns([2, 1])
    with coluna_mapa:
        mapa = criar_mapa(resultado, com_resumo=False)
        st.iframe(mapa.get_root().render(), height=560, alt="Mapa da rota otimizada")
    with coluna_resumo:
        distancia_total, tempo_total = st.columns(2)
        distancia_total.metric("Distância total", km)
        tempo_total.metric("Tempo total", tempo)
        st.caption("Sem trânsito nem tempo parado em cada parada.")

        st.subheader("Ordem das paradas")
        ordem = [
            {"Nº": str(numero), "Endereço": ponto["endereco"]}
            for numero, ponto in enumerate(resultado["paradas"])
        ]
        if resultado["voltar"]:
            ordem.append({"Nº": "↩", "Endereço": "Volta à origem"})
        st.dataframe(ordem, hide_index=True, column_config={"Nº": st.column_config.Column(width=40)})

        economia = resultado["segundos_lista"] - resultado["segundos_otimizado"]
        if math.isfinite(economia) and economia >= 60:
            st.caption(f"{round(economia / 60)} min a menos que na ordem em que você digitou.")


st.set_page_config(page_title="Roteirização", page_icon="🗺️", layout="wide")
st.title("Otimizador de rotas")
st.write("Cole os endereços e descubra a ordem de visita que leva menos tempo.")

chave = obter_chave()
if chave is None:
    st.error(
        "Falta a chave do OpenRouteService. Defina ORS_API_KEY no arquivo .env "
        "(local) ou em Secrets (Streamlit Cloud)."
    )
    st.stop()

texto = st.text_area(
    "Endereços (um por linha)",
    value="\n".join(ENDERECOS),
    height=180,
    help="Inclua número, cidade e estado. Ex.: Avenida Paulista, 1578, São Paulo, SP",
)
# Ignora linhas vazias e repetidas, mantendo a ordem.
enderecos = list(dict.fromkeys(linha.strip() for linha in texto.splitlines() if linha.strip()))

coluna_origem, coluna_perfil, coluna_volta = st.columns([3, 1, 1], vertical_alignment="bottom")
origem = coluna_origem.selectbox("Ponto de origem", enderecos)
perfil = coluna_perfil.selectbox("Perfil", list(PERFIS))
voltar = coluna_volta.toggle("Voltar à origem", value=True)

if len(enderecos) < 2:
    st.info("Informe pelo menos dois endereços.")

consulta = (tuple(enderecos), origem, perfil, voltar)

if st.button("Otimizar rota", type="primary", disabled=len(enderecos) < 2):
    st.session_state.pop("resultado", None)
    with st.status("Otimizando a rota...", expanded=True) as status:
        try:
            resultado = calcular_rota(
                enderecos, origem, chave, voltar, PERFIS[perfil], ao_avancar=st.write
            )
        except RotaImpossivel as erro:
            status.update(label="Não foi possível montar a rota", state="error")
            falha = erro
        else:
            status.update(label="Rota pronta", state="complete", expanded=False)
            st.session_state["resultado"] = (consulta, resultado)
            falha = None
    if falha:
        st.error(str(falha))
        mostrar_descartados(falha.fora)

if "resultado" in st.session_state:
    consulta_feita, resultado = st.session_state["resultado"]
    if consulta_feita != consulta:
        st.info("Você mudou as opções. Clique em **Otimizar rota** para atualizar o resultado.")
    mostrar_resultado(resultado)
