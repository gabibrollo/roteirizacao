"""Geocodifica alguns endereços e mostra cada um num mapa interativo (mapa.html).

Fluxo: endereço (texto) -> geocodificador -> latitude/longitude -> marcador no mapa.
"""

import html
import re
import time
from pathlib import Path

import folium
import requests

# Troque à vontade. Quanto mais completo (rua, número, cidade, estado), melhor.
ENDERECOS = [
    "Avenida Paulista, 1578, São Paulo, SP, Brasil",  # MASP
    "Rua da Cantareira, 306, São Paulo, SP, Brasil",  # Mercado Municipal
    "Praça da Luz, 2, São Paulo, SP, Brasil",  # Pinacoteca
    "Praça Ramos de Azevedo, São Paulo, SP, Brasil",  # Theatro Municipal
    "Praça Charles Miller, São Paulo, SP, Brasil",  # Museu do Futebol
]

PASTA = Path(__file__).parent
ARQUIVO_MAPA = PASTA / "mapa.html"

ORS_URL = "https://api.heigit.org/pelias/v1/search"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
TIMEOUT = 15  # segundos

# Tipos de resultado do ORS precisos o bastante para um endereço.
# Os demais (bairro, cidade...) indicam que ele só achou a região.
TIPOS_PRECISOS = {"address", "venue", "street"}


class ServicoIndisponivel(Exception):
    """O serviço não respondeu direito (diferente de 'endereço não encontrado')."""


def ler_chave():
    """Lê ORS_API_KEY do arquivo .env. Devolve None se faltar ou for o placeholder."""
    try:
        linhas = (PASTA / ".env").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for linha in linhas:
        nome, _, valor = linha.partition("=")
        if nome.strip() == "ORS_API_KEY":
            valor = valor.strip().strip("\"'")
            return valor if valor and valor != "cole_aqui" else None
    return None


def buscar_json(url, params, headers):
    """Faz a requisição e devolve o JSON, ou lança ServicoIndisponivel."""
    try:
        resposta = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
        if resposta.status_code in (401, 403):
            raise ServicoIndisponivel(
                f"acesso recusado (HTTP {resposta.status_code}): "
                "chave inválida ou sem permissão"
            )
        if resposta.status_code == 429:
            raise ServicoIndisponivel("limite de requisições atingido (HTTP 429)")
        if not resposta.ok:
            raise ServicoIndisponivel(f"erro HTTP {resposta.status_code}")
        return resposta.json()
    except (requests.RequestException, ValueError) as erro:
        raise ServicoIndisponivel(f"falha na conexão ou resposta ({type(erro).__name__})")


def tem_numero(endereco):
    """Diz se o endereço traz número de porta, ex.: 'Avenida Paulista, 1578, ...'."""
    return re.search(r",\s*\d+[A-Za-z]?\s*(,|-|$)", endereco) is not None


def geocodificar_ors(endereco, chave):
    dados = buscar_json(
        ORS_URL,
        params={"text": endereco, "boundary.country": "BRA", "size": 1},
        headers={"Authorization": chave},
    )
    resultados = dados.get("features")
    if not resultados:
        return None
    # ATENÇÃO: o ORS devolve [longitude, latitude]; o folium espera [latitude, longitude].
    lon, lat = resultados[0]["geometry"]["coordinates"][:2]
    info = resultados[0]["properties"]
    tipo = info.get("layer")
    aproximado = (
        tipo not in TIPOS_PRECISOS
        or info.get("match_type") == "fallback"  # não achou o que foi pedido
        or (tipo == "street" and tem_numero(endereco))  # achou a rua, não o número
    )
    return {
        "lat": lat,
        "lon": lon,
        "nome": info.get("label", ""),
        "aproximado": aproximado,
        "fonte": "ORS",
    }


def geocodificar_nominatim(endereco):
    time.sleep(1)  # regra de uso do Nominatim: no máximo 1 requisição por segundo
    resultados = buscar_json(
        NOMINATIM_URL,
        params={"q": endereco, "format": "jsonv2", "countrycodes": "br", "limit": 1},
        headers={"User-Agent": "poc-mapa-minimo/0.1"},  # identificação obrigatória
    )
    if not resultados:
        return None
    # place_rank vai de país (4) a endereço (30); a partir de 26 é rua.
    precisao_minima = 30 if tem_numero(endereco) else 26
    return {
        "lat": float(resultados[0]["lat"]),
        "lon": float(resultados[0]["lon"]),
        "nome": resultados[0].get("display_name", ""),
        "aproximado": resultados[0].get("place_rank", 0) < precisao_minima,
        "fonte": "Nominatim",
    }


def geocodificar_todos(enderecos, chave):
    """Tenta o ORS e recorre ao Nominatim se o ORS falhar, não achar ou for impreciso."""
    encontrados, falhas = [], []
    usar_ors = True
    for endereco in enderecos:
        ponto = None
        if usar_ors:
            try:
                ponto = geocodificar_ors(endereco, chave)
            except ServicoIndisponivel as erro:
                print(f"AVISO: ORS indisponível: {erro}. Usando o Nominatim.\n")
                usar_ors = False
        if ponto is None or ponto["aproximado"]:
            try:
                alternativa = geocodificar_nominatim(endereco)
            except ServicoIndisponivel as erro:
                if ponto is None:
                    falhas.append((endereco, f"Nominatim: {erro}"))
                    continue
                alternativa = None  # fica com o ponto aproximado do ORS
            # Só troca o ponto do ORS se o do Nominatim for preciso.
            if alternativa and (ponto is None or not alternativa["aproximado"]):
                ponto = alternativa
        if ponto is None:
            falhas.append((endereco, "não encontrado"))
        else:
            encontrados.append({"endereco": endereco, **ponto})
    return encontrados, falhas


def criar_mapa(pontos):
    # Fundo da Esri: funciona sem chave, mesmo com o mapa aberto direto do disco.
    mapa = folium.Map(tiles="Esri WorldStreetMap")
    for ponto in pontos:
        texto = (
            f"<b>{html.escape(ponto['endereco'])}</b><br>"
            f"Encontrado: {html.escape(ponto['nome'])}<br>"
            f"{ponto['lat']:.6f}, {ponto['lon']:.6f} ({ponto['fonte']})"
        )
        folium.Marker(
            location=[ponto["lat"], ponto["lon"]],
            popup=folium.Popup(texto, max_width=300),  # aparece ao clicar
            tooltip=html.escape(ponto["endereco"]),  # aparece ao passar o mouse
            icon=folium.Icon(color="orange" if ponto["aproximado"] else "blue"),
        ).add_to(mapa)
    # Ajusta zoom e posição para caberem todos os pontos.
    coordenadas = [[p["lat"], p["lon"]] for p in pontos]
    mapa.fit_bounds(coordenadas, max_zoom=16)
    mapa.save(str(ARQUIVO_MAPA))


def main():
    chave = ler_chave()
    if chave is None:
        print("Cole sua chave do ORS no arquivo .env (ORS_API_KEY=...) e rode de novo.")
        return

    print(f"Geocodificando {len(ENDERECOS)} endereços...\n")
    encontrados, falhas = geocodificar_todos(ENDERECOS, chave)

    for ponto in encontrados:
        situacao = "APROXIMADO" if ponto["aproximado"] else "OK"
        print(f"[{situacao}] {ponto['endereco']}")
        print(f"     lat {ponto['lat']:.6f}, lon {ponto['lon']:.6f} | {ponto['fonte']}")
        print(f"     encontrado como: {ponto['nome']}")
        if ponto["aproximado"]:
            print("     ATENÇÃO: não achou o ponto exato (só a rua ou região), confira no mapa")
    for endereco, motivo in falhas:
        print(f"[FALHOU] {endereco}\n     {motivo}")

    fontes = sorted({p["fonte"] for p in encontrados})
    print(f"\n{len(encontrados)} de {len(ENDERECOS)} encontrados.", end=" ")
    print(f"Serviço usado: {', '.join(fontes) or 'nenhum'}")

    if not encontrados:
        print("Nenhum ponto para mostrar; o mapa não foi gerado.")
        return
    try:
        criar_mapa(encontrados)
    except OSError as erro:
        print(f"Não consegui salvar o mapa: {erro}")
        return
    print(f"Mapa salvo em: {ARQUIVO_MAPA}")


if __name__ == "__main__":
    main()
