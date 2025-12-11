import streamlit as st
import pandas as pd
import tempfile
import os

st.set_page_config(page_title="Generatore Offerte", layout="centered")
st.title("Generatore Offerte – Convertitore CSV")
st.write("Carica un file (TXT, CSV, Excel, PDF), scegli la maggiorazione e scarica il CSV finale.")

uploaded = st.file_uploader("Carica file", type=["txt", "csv", "xlsx", "xls", "pdf"])
perc = st.number_input("Percentuale da aggiungere (%)", min_value=0.0, max_value=1000.0, value=10.0, step=0.1)

def process_dataframe(df, perc):
    df = df.fillna("")

    # prima colonna → "P"
    if df.shape[1] >= 1:
        df.iloc[:, 0] = "P"
    else:
        st.error("Il file non contiene colonne valide.")
        return None

    # colonna prezzo = quarta colonna (indice 3)
    if df.shape[1] < 4:
        st.error("Il file non contiene almeno 4 colonne (no colonna prezzo alla posizione prevista).")
        return None

    try:
        df.iloc[:, 3] = df.iloc[:, 3].astype(str).str.replace(",", ".").astype(float)
        df.iloc[:, 3] = df.iloc[:, 3] * (1 + perc / 100)
        df.iloc[:, 3] = df.iloc[:, 3].apply(lambda x: f"{x:.2f}".replace(".", ","))
    except Exception as e:
        st.error(f"Errore nella conversione dei prezzi: {e}")
        return None

    return df

def read_file(f):
    ext = os.path.splitext(f.name)[1].lower()

    if ext in [".txt", ".csv"]:
        try:
            return pd.read_csv(f, sep=";", header=None, dtype=str)
        except Exception as e:
            st.error(f"Errore leggendo TXT/CSV: {e}")
            return None

    if ext in [".xls", ".xlsx"]:
        try:
            return pd.read_excel(f, header=None, dtype=str)
        except Exception as e:
            st.error(f"Errore leggendo Excel: {e}")
            return None

    if ext == ".pdf":
        try:
            # Use tabula-py if available; otherwise inform the user
            import tabula
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                tmp.write(f.read())
                tmp_path = tmp.name
            tables = tabula.read_pdf(tmp_path, pages="all", multiple_tables=True)
            if not tables:
                st.error("Nessuna tabella trovata nel PDF.")
                return None
            return pd.concat(tables, ignore_index=True)
        except Exception as e:
            st.error(f"Errore leggendo PDF (serve tabula-py e Java): {e}")
            return None

    st.error("Formato file non supportato.")
    return None

if uploaded:
    st.write(f"File caricato: {uploaded.name}")
    if st.button("Converti"):
        df = read_file(uploaded)
        if df is not None:
            result = process_dataframe(df, perc)
            if result is not None:
                st.success("File convertito!")
                csv_data = result.to_csv(index=False, sep=";", header=False).encode("utf-8")
                st.download_button("Scarica CSV", data=csv_data, file_name=os.path.splitext(uploaded.name)[0] + ".csv")
