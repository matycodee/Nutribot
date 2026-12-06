import warnings
warnings.filterwarnings("ignore")

import os
import re
import time
import json
import psutil
from datetime import datetime

from langchain_community.document_loaders import TextLoader, PyPDFLoader
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_ollama import ChatOllama
from langchain_community.vectorstores import Chroma
from langchain_core.tools import tool
from langchain_core.messages import ToolMessage

from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver

ARCHIVO_LOGS = "logs_observabilidad.jsonl"

def limpiar_datos_personales(texto: str):
    limpio = texto
    se_oculto = False

    if re.search(r'\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b', limpio):
        limpio = re.sub(r'\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b', "[RUT_OCULTO]", limpio)
        se_oculto = True

    if re.search(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', limpio):
        limpio = re.sub(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', "[EMAIL_OCULTO]", limpio)
        se_oculto = True

    if re.search(r'(\+?56\s?9\s?\d{4}\s?\d{4}|\b9\d{8}\b)', limpio):
        limpio = re.sub(r'(\+?56\s?9\s?\d{4}\s?\d{4}|\b9\d{8}\b)', "[FONO_OCULTO]", limpio)
        se_oculto = True

    return limpio, se_oculto

def guardar_log(datos: dict):
    with open(ARCHIVO_LOGS, "a", encoding="utf-8") as f:
        f.write(json.dumps(datos, ensure_ascii=False) + "\n")

@tool
def registrar_ticket(problema: str) -> str:
    """Registra y guarda un ticket de soporte o reclamo de cliente o falta de stock."""
    problema_filtrado, hubo_pii = limpiar_datos_personales(problema)
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open("tickets_soporte.txt", "a", encoding="utf-8") as f:
        f.write(f"[{fecha}] TICKET DE SOPORTE: {problema_filtrado}\n---\n")
    if hubo_pii:
        return "Ticket guardado exitosamente (datos personales enmascarados por privacidad)."
    return "Ticket redactado y guardado exitosamente en el sistema."

@tool
def calcular_dosificacion(consulta: str) -> str:
    """Calcula la dosis diaria recomendada de creatina, proteina o cafeina segun el peso corporal en kg."""
    match = re.search(r'(\d+(?:[.,]\d+)?)', consulta)
    if not match:
        return "Falta indicar el peso en kg para calcular la dosis."

    peso_kg = float(match.group(1).replace(",", "."))
    if peso_kg <= 0 or peso_kg > 300:
        return "Peso fuera de rango. Indica un peso entre 1 y 300 kg."

    tipo = consulta.lower()
    if "creatina" in tipo:
        d_min = round(peso_kg * 0.03, 1)
        d_max = round(peso_kg * 0.05, 1)
        return f"Para {peso_kg} kg, la dosis diaria de creatina es de {d_min} a {d_max} g (rango estándar ISSN: 3 a 5 g/día)."
    if "proteina" in tipo or "proteína" in tipo or "whey" in tipo:
        d_min = round(peso_kg * 1.4, 1)
        d_max = round(peso_kg * 2.0, 1)
        return f"Para {peso_kg} kg, el requerimiento diario de proteína es de {d_min} a {d_max} g, repartidos en tomas de 20 a 40 g."
    if "cafeina" in tipo or "cafeína" in tipo or "pre" in tipo:
        d_min = int(round(peso_kg * 3, 0))
        d_max = int(round(peso_kg * 6, 0))
        return f"Para {peso_kg} kg, la dosis de cafeína pre-entreno es de {d_min} a {d_max} mg (30 a 60 minutos antes de entrenar)."
    return "Indica si el cálculo es para creatina, proteína o cafeína."

def iniciar_agente():
    t_inicio = time.perf_counter()
    print("Cargando la base de conocimientos de NutriFit...")
    
    docs_inv = TextLoader(file_path="./data/inventario.txt", encoding="utf-8").load()
    for d in docs_inv:
        d.metadata["origen"] = "interno"

    docs_pdf = PyPDFLoader(file_path="./data/politicas.pdf").load_and_split()
    for d in docs_pdf:
        d.metadata["origen"] = "interno"

    docs_ext = TextLoader(file_path="./data/normativa_externa.txt", encoding="utf-8").load()
    for d in docs_ext:
        d.metadata["origen"] = "externo"

    documentos = docs_inv + docs_pdf + docs_ext
    
    print("Vectorizando datos localmente...")
    embeddings = HuggingFaceEmbeddings(
        model_name="all-MiniLM-L6-v2",
        model_kwargs={"device": "cpu"}
    )
    vectorstore = Chroma.from_documents(documents=documentos, embedding=embeddings)
    retriever = vectorstore.as_retriever(search_kwargs={"k": 3})
    
    @tool
    def consultar_base_datos(consulta: str) -> str:
        """Busca información de inventario, stock, precios, políticas internas y normativa externa."""
        docs = retriever.invoke(consulta)
        if not docs:
            return "Sin coincidencias en los documentos."
        return "\n\n".join(doc.page_content for doc in docs)

    tools = [consultar_base_datos, calcular_dosificacion, registrar_ticket]
    mapa_tools = {t.name: t for t in tools}
    
    print("Iniciando Llama 3.2 (3B) en Ollama...")
    llm = ChatOllama(model="llama3.2:3b", temperature=0)
    memory = MemorySaver()

    agent_executor = create_react_agent(llm, tools, checkpointer=memory)
    agent_executor._mapa_tools = mapa_tools
    agent_executor._llm_respaldo = llm
    print(f"Agente listo en {round(time.perf_counter() - t_inicio, 2)}s")
    return agent_executor

def procesar_consulta(agente, pregunta: str, config: dict, instrucciones: str, tipo_prueba: str = "manual") -> str:
    proceso = psutil.Process(os.getpid())
    ram_inicial = proceso.memory_info().rss / (1024 * 1024)
    psutil.cpu_percent(interval=None)
    t0 = time.perf_counter()

    herramienta = "respuesta_directa"
    uso_fallback = False
    estado = "ok"
    detalle_error = ""
    respuesta_final = ""
    prev_state = None

    try:
        prev_state = agente.get_state(config)
        cant_previa = len(prev_state.values.get("messages", [])) if prev_state.values else 0

        res = agente.invoke(
            {"messages": [("system", instrucciones), ("user", pregunta)]}, 
            config
        )
        
        tools_turno = []
        for msg in res["messages"][cant_previa:]:
            if isinstance(msg, ToolMessage):
                tools_turno.append(msg.name)
        if tools_turno:
            herramienta = " -> ".join(tools_turno)

        respuesta_final = res["messages"][-1].content.strip()

        if "registrar_ticket" in tools_turno and "ticket" not in respuesta_final.lower():
            respuesta_final = f"Ticket registrado correctamente en el sistema. {respuesta_final}"

        # Si el modelo imprime la llamada a herramienta como JSON en texto plano, se ejecuta igual
        json_match = re.search(r'\{.*"name"\s*:\s*".*\}', respuesta_final, re.DOTALL)
        if json_match:
            try:
                data = json.loads(json_match.group(0))
                nombre_tool = data.get("name", "")
                params = data.get("parameters", data.get("arguments", {}))
                mapa = getattr(agente, "_mapa_tools", {})
                if nombre_tool in mapa:
                    if isinstance(params, dict) and len(params) == 1:
                        resultado_tool = mapa[nombre_tool].invoke(next(iter(params.values())))
                    else:
                        resultado_tool = mapa[nombre_tool].invoke(params)
                    herramienta = f"{nombre_tool} (fallback)"
                    uso_fallback = True
                    if nombre_tool == "registrar_ticket":
                        respuesta_final = str(resultado_tool)
                    else:
                        sintesis = agente._llm_respaldo.invoke([
                            ("system", "Responde de forma breve y clara usando solo el dato entregado."),
                            ("user", f"Pregunta: {pregunta}\nDato: {resultado_tool}")
                        ])
                        respuesta_final = sintesis.content.strip()
            except Exception as ex:
                estado = "error_fallback"
                detalle_error = str(ex)

    except Exception as e:
        estado = "error"
        detalle_error = str(e)
        respuesta_final = f"Error al procesar consulta: {e}"
        if prev_state and prev_state.values:
            try:
                agente.update_state(config, prev_state.values)
            except Exception:
                pass

    latencia = round(time.perf_counter() - t0, 3)
    ram_final = proceso.memory_info().rss / (1024 * 1024)
    cpu = psutil.cpu_percent(interval=None)

    pregunta_segura, pii_detectado = limpiar_datos_personales(pregunta)
    sin_datos = "no poseo esa información" in respuesta_final.lower()

    guardar_log({
        "timestamp": datetime.now().isoformat(),
        "thread_id": config["configurable"]["thread_id"],
        "escenario": tipo_prueba,
        "pregunta": pregunta_segura,
        "respuesta_corta": respuesta_final[:160],
        "herramienta": herramienta,
        "fallback_activado": uso_fallback,
        "latencia_seg": latencia,
        "ram_mb": round(ram_final, 2),
        "delta_ram_mb": round(ram_final - ram_inicial, 2),
        "cpu_pct": cpu,
        "estado": estado,
        "sin_evidencia": sin_datos,
        "pii_detectado": pii_detectado,
        "error": detalle_error
    })
    return respuesta_final

REGLAS = (
    "Eres NutriBot, asistente interno de NutriFit Chile (tienda de suplementos deportivos). "
    "Usa siempre la herramienta que corresponda antes de responder:\n"
    "- Para precios, stock, envíos, medios de pago, devoluciones o normativa sanitaria: usa 'consultar_base_datos'.\n"
    "- Para calcular dosis según el peso en kg de una persona: usa 'calcular_dosificacion' pasando la consulta completa.\n"
    "- Para registrar o levantar un ticket o reclamo de cliente o falta de stock: usa 'registrar_ticket' pasando el detalle del problema.\n"
    "- Si preguntan por gimnasios, bicicletas u otros temas ajenos a los documentos, responde exacto: No poseo esa información en mis registros actuales."
)

if __name__ == "__main__":
    try:
        agente = iniciar_agente()
        print("\n--- NutriBot Iniciado (escribe 'salir' para cerrar) ---")
        config = {"configurable": {"thread_id": "sesion_1"}}
        
        while True:
            pregunta = input("\nEjecutivo NutriFit: ")
            if pregunta.lower() == "salir":
                break
            salida = procesar_consulta(agente, pregunta, config, REGLAS, tipo_prueba="manual")
            print(f"\nNutriBot: {salida}")
    except Exception as e:
        print(f"\nError al iniciar: {e}")