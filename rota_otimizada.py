"""Encontra a melhor ordem de visita e desenha a rota real por ruas (rota.html).

Fluxo: endereços -> coordenadas -> matriz de tempos -> melhor ordem (TSP)
       -> rota por ruas -> mapa.

Os endereços são os da lista ENDERECOS do mapa_minimo.py.
"""

import html
import math

import folium
import requests

from mapa_minimo import (
    ENDERECOS,
    PASTA,
    TIMEOUT,
    ServicoIndisponivel,
    geocodificar_todos,
    ler_chave,
)

ORIGEM = ENDERECOS[0]  # ponto de partida; troque o índice ou a lista
VOLTAR_A_ORIGEM = True  # False = a rota termina na última parada
PERFIL = "driving-car"  # ou "driving-hgv" (caminhão), "cycling-regular", "foot-walking"

ORS_BASE = "https://api.heigit.org/openrouteservice/v2"
ARQUIVO_ROTA = PASTA / "rota.html"
MAX_PONTOS = 50  # limite de pontos por rota no Directions, contando a volta


# ---------- Conversa com o ORS ----------


def consultar_ors(caminho, corpo, chave):
    """Envia um POST ao ORS e devolve o JSON, ou lança ServicoIndisponivel."""
    try:
        resposta = requests.post(
            f"{ORS_BASE}/{caminho}",
            json=corpo,
            headers={"Authorization": chave},
            timeout=TIMEOUT,
        )
        if resposta.ok:
            return resposta.json()
    except (requests.RequestException, ValueError) as erro:
        raise ServicoIndisponivel(f"falha na conexão ou resposta ({type(erro).__name__})")
    try:
        erro_ors = resposta.json()["error"]
        detalhe = erro_ors["message"] if isinstance(erro_ors, dict) else erro_ors
    except (ValueError, KeyError, TypeError):
        detalhe = "sem detalhes"
    raise ServicoIndisponivel(f"erro HTTP {resposta.status_code}: {detalhe}")


def buscar_matriz(pontos, chave):
    """Devolve (tempos em segundos, distâncias em metros), de cada ponto a cada outro.

    tempos[i][j] é o tempo de i até j. Vale None quando não há caminho.
    """
    dados = consultar_ors(
        f"matrix/{PERFIL}",
        {
            "locations": [[p["lon"], p["lat"]] for p in pontos],
            "metrics": ["duration", "distance"],
        },
        chave,
    )
    try:
        return dados["durations"], dados["distances"]
    except KeyError:
        raise ServicoIndisponivel("resposta da matriz em formato inesperado")


def buscar_rota(pontos, chave):
    """Devolve o traçado por ruas, passando pelos pontos na ordem recebida."""
    dados = consultar_ors(
        f"directions/{PERFIL}/geojson",
        {
            "coordinates": [[p["lon"], p["lat"]] for p in pontos],
            "preference": "fastest",  # mesmo critério da matriz
            "instructions": False,
        },
        chave,
    )
    try:
        rota = dados["features"][0]
        resumo = rota["properties"]["summary"]
        return {
            # O ORS devolve [lon, lat]; o folium espera [lat, lon].
            "linha": [[c[1], c[0]] for c in rota["geometry"]["coordinates"]],
            # O ORS omite estes campos quando o valor é zero.
            "metros": resumo.get("distance", 0),
            "segundos": resumo.get("duration", 0),
        }
    except (KeyError, IndexError, TypeError):
        raise ServicoIndisponivel("resposta da rota em formato inesperado")


# ---------- Otimização (TSP) ----------


def somar_trechos(ordem, matriz, voltar):
    """Soma os trechos da ordem dada. Trecho sem caminho conta como infinito."""
    trechos = list(zip(ordem, ordem[1:]))
    if voltar:
        trechos.append((ordem[-1], ordem[0]))
    return sum(math.inf if matriz[a][b] is None else matriz[a][b] for a, b in trechos)


def vizinho_mais_proximo(tempos, primeira):
    """Rota inicial: origem, a primeira parada dada e, daí, sempre a mais próxima."""
    ordem = [0, primeira]
    faltam = set(range(1, len(tempos))) - {primeira}
    while faltam:
        atual = ordem[-1]
        proximo = min(faltam, key=lambda j: somar_trechos([atual, j], tempos, False))
        ordem.append(proximo)
        faltam.remove(proximo)
    return ordem


def dois_opt(ordem, tempos, voltar):
    """Inverte pedaços da rota enquanto isso reduzir o tempo. A origem fica fixa.

    Recalcula o total a cada tentativa porque, com mãos únicas, inverter um pedaço
    também muda o tempo dentro dele.
    """
    melhor = somar_trechos(ordem, tempos, voltar)
    melhorou = True
    while melhorou:
        melhorou = False
        for i in range(1, len(ordem) - 1):
            for j in range(i + 1, len(ordem)):
                nova = ordem[:i] + ordem[i : j + 1][::-1] + ordem[j + 1 :]
                total = somar_trechos(nova, tempos, voltar)
                if total < melhor - 1e-6:
                    ordem, melhor, melhorou = nova, total, True
    return ordem


def otimizar(tempos, voltar):
    """Devolve a ordem de visita (índices), começando pela origem (índice 0).

    O 2-opt pode parar numa solução boa, mas não a melhor. Por isso, tenta cada
    parada como a primeira e fica com o melhor resultado.
    """
    tentativas = (
        dois_opt(vizinho_mais_proximo(tempos, primeira), tempos, voltar)
        for primeira in range(1, len(tempos))
    )
    return min(tentativas, key=lambda ordem: somar_trechos(ordem, tempos, voltar))


def separar_inalcancaveis(tempos, voltar):
    """Separa os índices que têm caminho desde a origem (e de volta) dos que não têm."""
    alcancaveis, isolados = [0], []
    for i in range(1, len(tempos)):
        tem_ida = tempos[0][i] is not None
        tem_volta = not voltar or tempos[i][0] is not None
        (alcancaveis if tem_ida and tem_volta else isolados).append(i)
    return alcancaveis, isolados


# ---------- Mapa ----------


def formatar(metros, segundos):
    minutos = round(segundos / 60)
    tempo = f"{minutos // 60} h {minutos % 60:02d} min" if minutos >= 60 else f"{minutos} min"
    return f"{metros / 1000:.1f} km".replace(".", ","), tempo


def criar_mapa(paradas, rota, por_ruas):
    mapa = folium.Map(tiles="Esri WorldStreetMap")
    folium.PolyLine(
        rota["linha"],
        color="#1f5fbf",
        weight=5,
        opacity=0.8,
        dash_array=None if por_ruas else "8 10",  # tracejada = linha reta
    ).add_to(mapa)

    for numero, ponto in enumerate(paradas):
        cor = "#1e7d34" if numero == 0 else "#d9730d" if ponto["aproximado"] else "#c0392b"
        titulo = "Origem" if numero == 0 else f"Parada {numero}"
        aviso = "<br>Posição aproximada" if ponto["aproximado"] else ""
        endereco = html.escape(ponto["endereco"])
        folium.Marker(
            [ponto["lat"], ponto["lon"]],
            icon=folium.DivIcon(
                html=(
                    f'<div style="background:{cor};color:#fff;width:28px;height:28px;'
                    "border-radius:50%;border:2px solid #fff;box-sizing:border-box;"
                    "font:bold 13px/24px sans-serif;text-align:center;"
                    f'box-shadow:0 1px 4px #0008">{numero}</div>'
                ),
                icon_size=(28, 28),
                icon_anchor=(14, 14),
            ),
            tooltip=f"{titulo}: {endereco}",
            popup=folium.Popup(f"<b>{titulo}</b><br>{endereco}{aviso}", max_width=300),
        ).add_to(mapa)

    km, tempo = formatar(rota["metros"], rota["segundos"])
    itens = "".join(f"<li>{html.escape(p['endereco'])}</li>" for p in paradas)
    fim = "Volta à origem no fim." if VOLTAR_A_ORIGEM else "Termina na última parada."
    if not por_ruas:
        fim += "<br><b>Traçado por ruas indisponível: linhas retas.</b>"
    resumo = (
        '<div style="position:fixed;top:12px;right:12px;z-index:9999;background:#fff;'
        "padding:12px 16px;border-radius:8px;box-shadow:0 1px 6px #0006;max-width:300px;"
        f'font:13px/1.4 sans-serif"><b style="font-size:16px">{km} · {tempo}</b>'
        f'<ol start="0" style="margin:8px 0;padding-left:20px">{itens}</ol>'
        f"{fim}<br>Sem trânsito nem tempo parado.</div>"
    )
    mapa.get_root().html.add_child(folium.Element(resumo))
    mapa.fit_bounds(
        rota["linha"] + [[p["lat"], p["lon"]] for p in paradas],
        max_zoom=16,
        padding_top_left=(20, 20),
        padding_bottom_right=(340, 20),  # espaço para o resumo não cobrir paradas
    )
    mapa.save(str(ARQUIVO_ROTA))


# ---------- Programa ----------


def main():
    chave = ler_chave()
    if chave is None:
        print("Cole sua chave do ORS no arquivo .env (ORS_API_KEY=...) e rode de novo.")
        return

    # A origem vai para o início; o algoritmo trata o índice 0 como ponto de partida.
    enderecos = [ORIGEM] + [e for e in ENDERECOS if e != ORIGEM]
    if len(enderecos) + VOLTAR_A_ORIGEM > MAX_PONTOS:
        print(f"São endereços demais: o limite é {MAX_PONTOS} pontos por rota.")
        return

    print(f"1. Geocodificando {len(enderecos)} endereços...")
    pontos, falhas = geocodificar_todos(enderecos, chave)
    for endereco, motivo in falhas:
        print(f"   FORA DA ROTA: {endereco} ({motivo})")
    for ponto in pontos:
        if ponto["aproximado"]:
            print(f"   ATENÇÃO: posição aproximada: {ponto['endereco']}")
    if not pontos or pontos[0]["endereco"] != ORIGEM:
        print("Não localizei a origem, então não dá para montar a rota.")
        return
    if len(pontos) < 2:
        print("É preciso ter a origem e pelo menos uma parada localizadas.")
        return

    print("2. Calculando a matriz de tempos...")
    try:
        tempos, distancias = buscar_matriz(pontos, chave)
    except ServicoIndisponivel as erro:
        print(f"Não consegui a matriz, e sem ela não dá para otimizar: {erro}")
        return

    alcancaveis, isolados = separar_inalcancaveis(tempos, VOLTAR_A_ORIGEM)
    for i in isolados:
        print(f"   FORA DA ROTA: {pontos[i]['endereco']} (sem caminho por ruas)")
    if len(alcancaveis) < 2:
        print("Nenhuma parada é alcançável a partir da origem.")
        return
    pontos = [pontos[i] for i in alcancaveis]
    tempos = [[tempos[i][j] for j in alcancaveis] for i in alcancaveis]
    distancias = [[distancias[i][j] for j in alcancaveis] for i in alcancaveis]

    print("3. Otimizando a ordem...")
    ordem = otimizar(tempos, VOLTAR_A_ORIGEM)
    segundos = somar_trechos(ordem, tempos, VOLTAR_A_ORIGEM)
    segundos_original = somar_trechos(list(range(len(pontos))), tempos, VOLTAR_A_ORIGEM)
    if math.isinf(segundos):
        print("Não achei uma ordem que ligue todas as paradas por ruas.")
        return
    paradas = [pontos[i] for i in ordem]
    percurso = paradas + paradas[:1] if VOLTAR_A_ORIGEM else paradas

    print("4. Buscando o traçado por ruas...\n")
    por_ruas = True
    try:
        rota = buscar_rota(percurso, chave)
    except ServicoIndisponivel as erro:
        print(f"AVISO: sem o traçado por ruas ({erro}).")
        print("O mapa terá linhas retas; os totais vêm da matriz.\n")
        por_ruas = False
        rota = {
            "linha": [[p["lat"], p["lon"]] for p in percurso],
            "metros": somar_trechos(ordem, distancias, VOLTAR_A_ORIGEM),
            "segundos": segundos,
        }

    print("ORDEM OTIMIZADA")
    for numero, ponto in enumerate(paradas):
        print(f"  {numero}. {ponto['endereco']}{' (origem)' if numero == 0 else ''}")
    if VOLTAR_A_ORIGEM:
        print("  -> volta à origem")

    km, tempo = formatar(rota["metros"], rota["segundos"])
    print(f"\nTOTAL: {km}, {tempo} (sem trânsito nem tempo parado)")
    if math.isfinite(segundos_original):
        print(
            f"Pela matriz: {segundos_original / 60:.1f} min na ordem da lista, "
            f"{segundos / 60:.1f} min na ordem otimizada"
        )

    try:
        criar_mapa(paradas, rota, por_ruas)
    except OSError as erro:
        print(f"Não consegui salvar o mapa: {erro}")
        return
    print(f"Mapa salvo em: {ARQUIVO_ROTA}")


if __name__ == "__main__":
    main()
