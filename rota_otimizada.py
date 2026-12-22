"""Encontra a melhor ordem de visita e desenha a rota real por ruas (rota.html).

Fluxo: endereços -> coordenadas -> matriz de tempos -> melhor ordem (TSP)
       -> rota por ruas -> mapa.

Pelo terminal, usa a lista ENDERECOS do mapa_minimo.py e as opções abaixo.
O app.py (Streamlit) importa daqui calcular_rota e criar_mapa.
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

# Opções usadas ao rodar este arquivo pelo terminal.
ORIGEM = ENDERECOS[0]  # ponto de partida; troque o índice ou a lista
VOLTAR_A_ORIGEM = True  # False = a rota termina na última parada
PERFIL = "driving-car"  # ou "driving-hgv" (caminhão), "cycling-regular", "foot-walking"

ORS_BASE = "https://api.heigit.org/openrouteservice/v2"
ARQUIVO_ROTA = PASTA / "rota.html"
MAX_PONTOS = 50  # limite de pontos por rota no Directions, contando a volta


class RotaImpossivel(Exception):
    """Não dá para montar a rota. `fora` lista os (endereço, motivo) já descartados."""

    def __init__(self, mensagem, fora=()):
        super().__init__(mensagem)
        self.fora = list(fora)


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


def buscar_matriz(pontos, chave, perfil):
    """Devolve (tempos em segundos, distâncias em metros), de cada ponto a cada outro.

    tempos[i][j] é o tempo de i até j. Vale None quando não há caminho.
    """
    dados = consultar_ors(
        f"matrix/{perfil}",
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


def buscar_rota(pontos, chave, perfil):
    """Devolve o traçado por ruas, passando pelos pontos na ordem recebida."""
    dados = consultar_ors(
        f"directions/{perfil}/geojson",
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


def texto_seguro(texto):
    """Neutraliza HTML, JavaScript e modelos do folium num texto digitado."""
    texto = html.escape(texto)
    for caractere in "`$\\{}":
        texto = texto.replace(caractere, f"&#{ord(caractere)};")
    return texto


def criar_mapa(resultado, com_resumo=True):
    """Devolve o mapa folium com a rota. O resumo é um quadro sobre o próprio mapa."""
    paradas, rota, por_ruas = (resultado[c] for c in ("paradas", "rota", "por_ruas"))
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
        endereco = texto_seguro(ponto["endereco"])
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

    if com_resumo:
        mapa.get_root().html.add_child(folium.Element(montar_resumo(resultado)))
    mapa.fit_bounds(
        rota["linha"] + [[p["lat"], p["lon"]] for p in paradas],
        max_zoom=16,
        padding_top_left=(20, 20),
        # espaço para o resumo não cobrir paradas
        padding_bottom_right=(340 if com_resumo else 20, 20),
    )
    return mapa


def montar_resumo(resultado):
    km, tempo = formatar(resultado["rota"]["metros"], resultado["rota"]["segundos"])
    itens = "".join(f"<li>{texto_seguro(p['endereco'])}</li>" for p in resultado["paradas"])
    fim = "Volta à origem no fim." if resultado["voltar"] else "Termina na última parada."
    if not resultado["por_ruas"]:
        fim += "<br><b>Traçado por ruas indisponível: linhas retas.</b>"
    return (
        '<div style="position:fixed;top:12px;right:12px;z-index:9999;background:#fff;'
        "padding:12px 16px;border-radius:8px;box-shadow:0 1px 6px #0006;max-width:300px;"
        f'font:13px/1.4 sans-serif"><b style="font-size:16px">{km} · {tempo}</b>'
        f'<ol start="0" style="margin:8px 0;padding-left:20px">{itens}</ol>'
        f"{fim}<br>Sem trânsito nem tempo parado.</div>"
    )


# ---------- Fluxo completo ----------


def calcular_rota(enderecos, origem, chave, voltar, perfil, ao_avancar=print):
    """Faz tudo, dos endereços à rota, e devolve um dicionário com o resultado.

    ao_avancar recebe o texto de cada etapa, para mostrar o progresso.
    Lança RotaImpossivel quando não há rota a mostrar.
    """
    # A origem vai para o início; o algoritmo trata o índice 0 como ponto de partida.
    enderecos = [origem] + [e for e in enderecos if e != origem]
    if len(enderecos) < 2:
        raise RotaImpossivel("É preciso ter a origem e pelo menos uma parada.")
    if len(enderecos) + voltar > MAX_PONTOS:
        raise RotaImpossivel(
            f"São endereços demais: o limite é {MAX_PONTOS} pontos por rota, contando a volta."
        )

    ao_avancar(f"1. Geocodificando {len(enderecos)} endereços...")
    pontos, fora = geocodificar_todos(enderecos, chave)
    if not pontos or pontos[0]["endereco"] != origem:
        raise RotaImpossivel("Não localizei a origem, então não dá para montar a rota.", fora)
    if len(pontos) < 2:
        raise RotaImpossivel("Nenhuma parada foi localizada.", fora)

    ao_avancar("2. Calculando a matriz de tempos...")
    try:
        tempos, distancias = buscar_matriz(pontos, chave, perfil)
    except ServicoIndisponivel as erro:
        raise RotaImpossivel(
            f"Não consegui a matriz, e sem ela não dá para otimizar: {erro}", fora
        )

    alcancaveis, isolados = separar_inalcancaveis(tempos, voltar)
    fora += [(pontos[i]["endereco"], "sem caminho por ruas") for i in isolados]
    if len(alcancaveis) < 2:
        raise RotaImpossivel("Nenhuma parada é alcançável a partir da origem.", fora)
    pontos = [pontos[i] for i in alcancaveis]
    tempos = [[tempos[i][j] for j in alcancaveis] for i in alcancaveis]
    distancias = [[distancias[i][j] for j in alcancaveis] for i in alcancaveis]

    ao_avancar("3. Otimizando a ordem...")
    ordem = otimizar(tempos, voltar)
    segundos = somar_trechos(ordem, tempos, voltar)
    if math.isinf(segundos):
        raise RotaImpossivel("Não achei uma ordem que ligue todas as paradas por ruas.", fora)
    paradas = [pontos[i] for i in ordem]
    percurso = paradas + paradas[:1] if voltar else paradas

    ao_avancar("4. Buscando o traçado por ruas...")
    erro_tracado = None
    try:
        rota = buscar_rota(percurso, chave, perfil)
    except ServicoIndisponivel as erro:
        erro_tracado = str(erro)
        rota = {
            "linha": [[p["lat"], p["lon"]] for p in percurso],
            "metros": somar_trechos(ordem, distancias, voltar),
            "segundos": segundos,
        }

    return {
        "paradas": paradas,  # na ordem de visita; a primeira é a origem
        "rota": rota,
        "por_ruas": erro_tracado is None,
        "erro_tracado": erro_tracado,
        "voltar": voltar,
        "fora": fora,
        # Totais da matriz, para comparar a ordem da lista com a otimizada.
        "segundos_lista": somar_trechos(list(range(len(pontos))), tempos, voltar),
        "segundos_otimizado": segundos,
    }


# ---------- Programa (terminal) ----------


def main():
    chave = ler_chave()
    if chave is None:
        print("Cole sua chave do ORS no arquivo .env (ORS_API_KEY=...) e rode de novo.")
        return

    try:
        resultado = calcular_rota(ENDERECOS, ORIGEM, chave, VOLTAR_A_ORIGEM, PERFIL)
    except RotaImpossivel as erro:
        mostrar_descartados(erro.fora)
        print(erro)
        return

    mostrar_descartados(resultado["fora"])
    if not resultado["por_ruas"]:
        print(f"AVISO: sem o traçado por ruas ({resultado['erro_tracado']}).")
        print("O mapa terá linhas retas; os totais vêm da matriz.")

    print("\nORDEM OTIMIZADA")
    for numero, ponto in enumerate(resultado["paradas"]):
        nota = " (origem)" if numero == 0 else ""
        nota += " [posição aproximada]" if ponto["aproximado"] else ""
        print(f"  {numero}. {ponto['endereco']}{nota}")
    if resultado["voltar"]:
        print("  -> volta à origem")

    km, tempo = formatar(resultado["rota"]["metros"], resultado["rota"]["segundos"])
    print(f"\nTOTAL: {km}, {tempo} (sem trânsito nem tempo parado)")
    if math.isfinite(resultado["segundos_lista"]):
        print(
            f"Pela matriz: {resultado['segundos_lista'] / 60:.1f} min na ordem da lista, "
            f"{resultado['segundos_otimizado'] / 60:.1f} min na ordem otimizada"
        )

    try:
        criar_mapa(resultado).save(str(ARQUIVO_ROTA))
    except OSError as erro:
        print(f"Não consegui salvar o mapa: {erro}")
        return
    print(f"Mapa salvo em: {ARQUIVO_ROTA}")


def mostrar_descartados(fora):
    for endereco, motivo in fora:
        print(f"   FORA DA ROTA: {endereco} ({motivo})")


if __name__ == "__main__":
    main()
