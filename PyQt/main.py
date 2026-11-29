'''

'''

import sys, os, json
import config_manager
os.environ['VLC_VERBOSE'] = '-1'
import vlc
os.environ["PATH"] = os.path.dirname(__file__) + os.pathsep + os.environ["PATH"]
import mpv

from config_manager import settings

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QVBoxLayout, QMessageBox, QFileDialog,
    QDialog, QWidget, QTableWidgetItem, QAbstractItemView
    )
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtCore import QUrl, QSize, Qt, QThread
from PyQt5 import uic
from PyQt5.QtGui import QPixmap, QTransform, QIcon

from PIL import Image

from componentes.controles import ScrollableMessageBox, SpinnerOverlay
from componentes.dialogo_cantidad import DialogoSeleccionCantidad
from componentes.dialogo_provincias import DialogoProvincias
from componentes.video_player_vlc import VideoPlayer
from componentes.dialogo_backup_completo import DialogoTransferencia

from config_paths import (
    get_ruta_mapa_fotos_html, get_ruta_ui, ruta_json_unico, 
    get_ruta_principal, get_ruta_mapa_grupos_html,
    get_ruta_logo, get_ruta_backup, ruta_cache_json_geocoding,
    ruta_json_grupos, get_ruta_mapa_provincias_html, get_ruta_miniaturas
    )

from worker.mapa_worker import MapaWorker
from worker.copia_worker import CopiaWorker
from worker.mapa_grupos_worker import MapaGruposWorker

from bridge.bridge import Bridge

from copia_clasificador_fotos import obtener_archivos, cargar_json_unico, calcular_hash_md5

from componentes.dialogo_configuracion import ConfigDialog

from pagina_estadistica.pagina_estadistica import PaginaEstadisticas

from gestor_grupos.gestor_grupos import GestorGrupos
from gestor_grupos.dialogo_gestion_grupos import DialogoGestionGrupos

from autodiagnostico.dialogo.dialogo_autodiagnostico import DialogoAutodiagnostico
from autodiagnostico.programador_autodiagnostico import toca_ejecutar

from backup.backup_dialog import BackupDialog
from backup_completo.exportador_biblioteca import ExportadorBiblioteca
from backup_completo.importador_biblioteca import ImportadorBiblioteca

from utils.utils_cache import cargar_cache, guardar_cache, normalizar_texto
from utils.thread_manager import thread_manager

ARCHIVOS_SEL = {}  # clave: ruta_archivo, valor: hash_archivo
NUM_COLS = 7

class MapaWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self = uic.loadUi(get_ruta_ui(), self)
        self.showMaximized()

        # --- 1. CONFIGURACIÓN DE TAMAÑOS BASE PARA EL ESCALADO ---
        self.base_width = 1382
        self.base_height = 700
        self.setMinimumSize(800, 600)
        self.setMaximumSize(16777215, 16777215)

        # Referenciar al VideoPlayer abierto
        self.vp = None

        self.ruta_clasificacion = None
        self.lista_archivos = None
        self.miniaturas = True
        self.tamano_grande = False
        self.todos_clasificados = False

        # Inicializar exportación - importación.
        self.hilo_exportacion = None
        self.worker_exportacion = None

        self.hilo_importacion = None
        self.worker_importacion = None

        self.worker_actual = None

        # VLC Player
        self.vlc_instance = vlc.Instance()
        self.vlc_player = self.vlc_instance.media_player_new()

        # Crear un contenedor para el widget de MPV
        self.mpv_container = QWidget(self.labelVisor)
        self.mpv_container.setGeometry(self.labelVisor.rect())
        self.mpv_container.hide()

        # Crear instancia MPV embebida en el labelVisor
        self.mpv_player = mpv.MPV(
            wid=str(int(self.mpv_container.winId())),
            vo='gpu', # salida de video moderna
            hwdec='auto', # aceleración por hardware
            log_handler=None, # sin logs molestos
            ytdl=False
        )

        # Visor web
        self.view = QWebEngineView()
        # Mostramos el mapa o el logo.
        ruta_mapa = get_ruta_mapa_fotos_html()
        ruta_logo = get_ruta_logo()

        mostrar = ruta_mapa if os.path.exists(ruta_mapa) else ruta_logo

        self.view.load(QUrl.fromLocalFile(os.path.abspath(mostrar)))

        # Canal web
        self.channel = QWebChannel()
        self.bridge = Bridge(
            self.tableWidget,
            self.tableClasificacion,
            self.labelFechaListado,
            self.labelArchivosSeleccionadosClasificacion,
            self.labelMapaActualizado,
            self.button_generar_mapa,
            self.button_sel_multiple,
            self.view,
            self.labelVisor,
            ruta_json_unico(),
            self.set_mapa_habilitado,
            self.contar_pendientes,
            self.contar_clasificados,
        )
        self.bridge.enviarRuta.connect(self.recibir_archivos_para_mostrar)
        self.bridge.enviarListaArchivos.connect(self.recibir_lista_archivos_para_mostrar)
        self.channel.registerObject("bridge", self.bridge)
        self.view.page().setWebChannel(self.channel)

        # No poder modificar el contenido de una celda de la tabla
        self.tableWidget.setEditTriggers(QAbstractItemView.NoEditTriggers)

        # Inicializar el config.ini.
        self.iniciar_config_ini()

        # Estado del mapa (actualizado o NO)
        self.mapa_actualizado = None
        mapa_ok = settings.value("Estado/mapa_generado") == "True"
        self.set_mapa_habilitado(mapa_ok) # También se actualiza 'Pendientes' al abrir

        # Señales
        self.bridge.actualizarFoto.connect(self.mostrar_foto)
        self.bridge.pendientes_actualizados.connect(self.actualizar_menu_pendientes)

        # Insertar visor web en el layout
        layout = QVBoxLayout(self.QWidget_foto)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.addWidget(self.view)

        # Inicializar tabla de clasificación.
        self.tableClasificacion = self.tableClasificacion
        
        self.tableClasificacion.setIconSize(QSize(150, 150))
        self.tableClasificacion.setShowGrid(False)
        self.tableClasificacion.setSelectionMode(QAbstractItemView.NoSelection)
        self.tableClasificacion.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tableClasificacion.setFocusPolicy(Qt.NoFocus)
        self.tableClasificacion.setAlternatingRowColors(False)
        self.tableClasificacion.verticalHeader().setVisible(False)
        self.tableClasificacion.horizontalHeader().setVisible(False)
        self.tableClasificacion.setStyleSheet("""
            QTableWidget {
                background: white;
                border: none;
            }
            QTableWidget::item {
                border: none;
                padding: 5px;
            }
            QTableWidget::item:hover {
                background: #f0f0f0;
                border-radius: 8px;
            }
        """)

        self.contar_pendientes()
        self.contar_clasificados()

        # ----------------------------------------
        # CONECTAR WIDGET A LA VISTA CLASIFICACION
        # ----------------------------------------       
        self.btnMiniaturas = self.button_miniaturas_clasificacion
        self.btnLista = self.button_lista_clasificacion

        self.btnMoverClasificacion = self.button_mover_clasificacion
        self.btnCopiarClasificacion = self.button_copiar_clasificacion
        self.btnCompartirClasificacion = self.button_compartir_clasificacion
        self.btnBorrarClasificacion = self.button_eliminar_clasificacion
        self.btnSeleccionarClasificacion = self.button_seleccionar_todos_clasificacion
        self.labelCarpetaOrigen = self.labelFechaListadoClasificacion
        self.labelArSelClasificacion = self.labelArchivosSeleccionadosClasificacion

        self.tableClasificacion.setColumnCount(NUM_COLS)

        for c in range(NUM_COLS):
            self.tableClasificacion.setColumnWidth(c, 180)

        # Acceder al stacked.
        self.stacked = self.stackedWidget
        self.pagina_estadistica = PaginaEstadisticas()
        layout = QVBoxLayout(self.pageEstadistica)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.pagina_estadistica)

        # Inicializar el gestor de grupos.
        self.gestor = GestorGrupos()

        indice = int(config_manager.settings.value("General/pantalla"))
        self.cambiar_vista(indice)

        self.contar_pendientes()
        self.contar_clasificados()
        self.signs_controls()
        self.iniciar_autodiagnostico_programado()

    # Función para escalar los widgets con respecto a la resolución y
    #   escala del equipo.
    def resizeEvent(self, a0):
        super().resizeEvent(a0)

        # Asegurarnos de que los tamaños base existan
        if not hasattr(self, "base_width") or not hasattr(self, "base_height"):
            return

        current_width = self.width()
        current_height = self.height()

        if self.base_width == 0 or self.base_height == 0:
            return

        # Factores de escala respecto a tu diseño original (1382x700)
        scale_x = current_width / self.base_width
        scale_y = current_height / self.base_height

        # --- 1. PÁGINA PRINCIPAL ---
        if hasattr(self, "QWidget_foto"):
            self.QWidget_foto.setGeometry(
                int(0 * scale_x),
                int(21 * scale_y),
                int(980 * scale_x),
                int(631 * scale_y),
            )

        if hasattr(self, "QWidget_visor_foto"):
            self.QWidget_visor_foto.setGeometry(
                int(990 * scale_x),
                int(331 * scale_y),
                int(350 * scale_x),
                int(321 * scale_y),
            )
            if hasattr(self, "labelVisor"):
                self.labelVisor.setGeometry(
                    int(5 * scale_x),
                    int(5 * scale_y),
                    int(340 * scale_x),
                    int(311 * scale_y),
                )
            if hasattr(self, "mpv_container"):
                self.mpv_container.setGeometry(self.labelVisor.rect())

        if hasattr(self, "button_generar_mapa"):
            self.button_generar_mapa.setGeometry(
                int(1040 * scale_x),
                int(-1 * scale_y),
                int(101 * scale_x),
                int(20 * scale_y),
            )

        if hasattr(self, "labelMapaActualizado"):
            self.labelMapaActualizado.setGeometry(
                int(1210 * scale_x),
                int(-10 * scale_y),
                int(131 * scale_x),
                int(31 * scale_y),
            )

        if hasattr(self, "QWidget_listado"):
            self.QWidget_listado.setGeometry(
                int(990 * scale_x),
                int(21 * scale_y),
                int(351 * scale_x),
                int(300 * scale_y),
            )
            if hasattr(self, "tableWidget"):
                self.tableWidget.setGeometry(
                    int(0 * scale_x),
                    int(49 * scale_y),
                    int(351 * scale_x),
                    int(251 * scale_y),
                )
            if hasattr(self, "labelFechaListado"):
                self.labelFechaListado.setGeometry(
                    int(0 * scale_x),
                    int(0 * scale_y),
                    int(351 * scale_x),
                    int(51 * scale_y),
                )

        # --- 2. PÁGINA DE CLASIFICACIÓN Y TABLA DINÁMICA ---
        if hasattr(self, "tableClasificacion"):
            self.tableClasificacion.setGeometry(
                int(0 * scale_x),
                int(50 * scale_y),
                int(1341 * scale_x),
                int(581 * scale_y),
            )

            # Ajuste dinámico de columnas según el ancho actual de la tabla
            ancho = self.tableClasificacion.width()
            col_width = 180
            num_cols = max(1, ancho // col_width)
            self.tableClasificacion.setColumnCount(num_cols)
            for c in range(num_cols):
                self.tableClasificacion.setColumnWidth(c, col_width)

        if hasattr(self, "labelFechaListadoClasificacion"):
            self.labelFechaListadoClasificacion.setGeometry(
                int(0 * scale_x),
                int(0 * scale_y),
                int(1341 * scale_x),
                int(51 * scale_y),
            )

    def cambiar_vista(self, indice):
        if self.ruta_clasificacion == None and self.lista_archivos == None and indice == 1: indice = 0
        self.chk_value = False

        acciones = [
            self.actionPrincipal,
            self.actionClasificacion,
            self.actionEstadistica
        ]
        for i, accion in enumerate(acciones):
            accion.setEnabled(i != indice)        

        self.stacked.setCurrentIndex(indice)
        self.bridge.set_vista(indice)
        
        config_manager.settings.setValue("General/pantalla", str(indice))
        config_manager.settings.sync()

        if indice == 0:
            self.bridge.modo_galeria = "normal"
            self.bridge.actualizar_tabla()
            mapa_ok = settings.value("Estado/mapa_generado") == "True"
            self.set_mapa_habilitado(mapa_ok)

        elif indice == 1:
            self.tamano_grande = True
            self.actionDesde_Movil.setEnabled(False)
            self.actionClasificar.setEnabled(False)
            self.labelCarpetaOrigen.setText(self.labelFechaListado.text())
            
            self.cambiarTamañoMiniaturas()

        elif indice == 2:
            self.actionDesde_Movil.setEnabled(False)
            self.actionClasificar.setEnabled(False)

    def recibir_archivos_para_mostrar(self, ruta):
        self.todos_clasificados = False

        if not ruta:
            return
        self.ruta_clasificacion = ruta
        self.lista_archivos = None

    def recibir_lista_archivos_para_mostrar(self, lista):
        self.todos_clasificados = False

        if not lista:
            return
        self.lista_archivos = lista
        self.ruta_clasificacion = None

    def cambiarTamañoMiniaturas(self):
        self.tamano_grande = not self.tamano_grande

        tamano = 180 if self.tamano_grande else 100

        self.btnMiniaturas.setIcon(
            QIcon("./PyQt/assets/vista_pequena.png")
            if self.tamano_grande
            else QIcon("./PyQt/assets/vista_grande.png")
        )
        self.btnMiniaturas.setToolTip(
            "Vista Pequeña" if self.tamano_grande else "Vista Grande"
        )

        if self.lista_archivos:
            self.bridge.cargar_galeria_desde_lista(self.lista_archivos, True, tamano)

        elif self.todos_clasificados:
            self.bridge.cargar_galeria_clasificados(True, tamano)

        else:
            self.bridge.cargar_galeria(self.ruta_clasificacion, True, tamano)

    def setLista(self):
        if self.lista_archivos:
            self.bridge.cargar_galeria_desde_lista(self.lista_archivos, False, 180)
        else:
            self.bridge.cargar_galeria(self.ruta_clasificacion, False, 180)

    def seleccion_multiple_clasificacion(self):
        nueva_visibilidad = False
        table = self.tableClasificacion
        columna = self.tableClasificacion.columnCount()
        num_filas = self.tableClasificacion.rowCount()
        self.chk_value = not self.chk_value
        state = self.chk_value

        for columna in range(columna):
            self.checked_unchecked_all_checkbox(
                nueva_visibilidad, table, columna, num_filas, state
            )

    # ============================================================
    # HABILITAR APLICACIÓN
    # ============================================================ 
    def set_mapa_habilitado(self, habilitado):
        # Deshabilitar el visor del mapa.
        self.view.setEnabled(habilitado)

        # Deshabilitar acciones del menú.
        self.actionDesde_Movil.setEnabled(habilitado)
        self.actionClasificar.setEnabled(habilitado)
        # Actualizamos el habilitado de 'Pendientes' por separado.
        self.bridge.cargar_pendientes()
        self.actionPendientes.setEnabled(habilitado)

        self.menuMapa.setEnabled(habilitado)

        if habilitado:
            self.labelMapaActualizado.setText("Mapa actualizado")
            self.labelMapaActualizado.setStyleSheet("color: green; font-weight: bold;")        
            self.button_generar_mapa.setVisible(False)
            self.mapa_actualizado = True
        else:
            self.labelMapaActualizado.setText("Mapa desactualizado")
            self.labelMapaActualizado.setStyleSheet("color: red; font-weight: bold;")        
            self.button_generar_mapa.setVisible(True)
            self.mapa_actualizado = False

    # ============================================================
    # GENERAR MAPA MANUALMENTE
    # ============================================================ 
    def generar_mapa_manual(self):
        self.mapa_actualizado = True

        self.labelMapaActualizado.setText("Generando mapa...")
        self.labelMapaActualizado.setStyleSheet("color: orange; font-weight: bold;")

        self.button_generar_mapa.setVisible(False)

        self.spinner_fotos = SpinnerOverlay(self.view, "Generando mapa...")
        self.spinner_fotos.show()

        self.worker_mapa = MapaWorker()

        # Registrar el hilo en el gestor.
        thread_manager.add(self.worker_mapa)
        
        self.worker_mapa.pendientes_actualizados.connect(self.bridge._reenviar_pendientes)
        self.worker_mapa.terminado.connect(self.mapa_finalizado)
        self.worker_mapa.start()

    # ============================================================
    # MOSTRAR FOTO O VIDEO
    # ============================================================
    def mostrar_foto(self, item=None):
        if isinstance(item, QTableWidgetItem):
            row = item.row()
            ruta_archivo = self.tableWidget.item(row, 2).text()
        else:
            if isinstance(item, str):
                ruta_archivo = item
            else:
                row = self.tableWidget.currentRow()
                if row < 0:
                    return
                ruta_archivo = self.tableWidget.item(row, 2).text()

        if not ruta_archivo:
            return
        
        extension = ruta_archivo.lower().split(".")[-1]

        # Imagen
        if extension in ["jpg", "jpeg", "png", "bmp", "gif"]:
            self.vlc_player.stop()
            self.mostrar_imagen(ruta_archivo)
            return
        
        # Video
        if extension in ["mp4", "avi", "mkv", "mov", "mts"]:
            self.mostrar_video(ruta_archivo)
            return
        
        print("Tipo de archivo no soportado: ", ruta_archivo)

    def mostrar_imagen(self, ruta_archivo):
        # Pausar MPV si estaba reproduciendo
        try:
            self.mpv_player.pause = True
        except:
            pass

        self.mpv_container.hide()

        try:
            img = Image.open(ruta_archivo)
            exif = img.getexif()

            orientacion = exif.get(274, 1)

            pixmap = QPixmap(ruta_archivo)
            transform = QTransform()
            if orientacion == 3:
                transform.rotate(180)
            elif orientacion == 6:
                transform.rotate(90)
            elif orientacion == 8:
                transform.rotate(270)

            pixmap = pixmap.transformed(transform)
            
            if not pixmap.isNull():
                self.labelVisor.setPixmap(pixmap)
                self.labelVisor.setScaledContents(True)
        except:
            pass

    def mostrar_video(self, ruta_archivo):
        # Limpiar imagen previa.
        self.labelVisor.clear()
        self.mpv_container.show()

        @self.mpv_player.property_observer('time-pos')
        def time_observer(_name, value):
            if value is not None and value >=5:
                self.mpv_player.pause = True

        # Reproducir con MPV
        self.mpv_player.pause = False
        self.mpv_player.play(ruta_archivo)

    def ver_video(self, row, column):
        if self.bridge.vista_actual == 0: # Tabla Principal
            ruta_archivo = self.tableWidget.item(row, 2).text()
            datos = self.labelFechaListado.text()

        elif self.bridge.vista_actual == 1: # Tabla Clasificación
            widget = self.tableClasificacion.cellWidget(row, column)
            if widget is None:
                return
            ruta_archivo = widget.ruta
            datos = self.labelCarpetaOrigen.text()
        
        # Pausar MPV
        try:
            self.mpv_player.pause = True
        except:
            pass

        # Si hay un reproductos abierto lo cerramos
        if self.vp is not None:
            self.vp.close()
            self.vp = None

        # Carpeta real del archivo SIEMPRE
        carpeta_real = os.path.dirname(ruta_archivo)

        if self.bridge.vista_actual == 0:
            self.vp = VideoPlayer(
                carpeta_real,
                ruta_archivo,
                datos
            )

        else:
            # Creamos uno nuevo.
            self.vp = VideoPlayer(
                None,
                ruta_archivo,
                datos,
                lista_archivos=self.bridge.lista_galeria_actual
            )

        self.vp.show()

    # ============================================================
    # COLUMNA SELECCIÓN
    # ============================================================
    def columna_seleccion(self):
        ARCHIVOS_SEL.clear()
        table = self.tableWidget
        columna = 0
        columna_oculta = table.isColumnHidden(columna)
        num_filas = table.rowCount()

        if not columna_oculta:
            nueva_visibilidad = True
            ancho_columna_1 = 200
        elif num_filas > 8:
            nueva_visibilidad = False
            ancho_columna_1 = 135
        else:
            nueva_visibilidad = False
            ancho_columna_1 = 155

        table.setColumnHidden(columna, nueva_visibilidad)
        table.setColumnWidth(1, ancho_columna_1)

        self.checked_unchecked_all_checkbox(
            nueva_visibilidad, table, columna, num_filas, False
        )

    def checked_unchecked_all_checkbox(self, nueva_visibilidad, table, columna, num_filas, state):
        if not nueva_visibilidad:
            for fila in range(num_filas):
                celda = table.cellWidget(fila, columna)
                if celda is not None:
                    layout = celda.layout()
                    if layout is not None and layout.count() > 0:
                        checkbox = layout.itemAt(0).widget()
                        if checkbox is not None:
                            checkbox.setChecked(state)

    # ============================================================
    # COPIA DESDE MÓVIL
    # ============================================================
    def select_movil(self):
        archivos = obtener_archivos()

        total = len(archivos)
        
        if total == 0:
            QMessageBox.warning(self, "Sin archivos", "No se encontraron archivos para clasificar.")
            return

        # 2️⃣ Mostrar diálogo de selección
        dlg = DialogoSeleccionCantidad(total, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        
        seleccion = dlg.obtener_resultado()

        # 3️⃣ Pasar parámetros al Bridge
        self.bridge.iniciar_clasificacion(
            None,
            seleccion["modo"],
            seleccion["inicio"],
            seleccion["fin"]
            )
        
        config_manager.settings.setValue("Estado/ultimo_intervalo", f"{seleccion['inicio']}-{seleccion['fin']}")
        config_manager.settings.sync()

    def iniciar_copia(self, carpeta_origen=None):
        self.spinner_copia = SpinnerOverlay(self, "Clasificando archivos...")
        self.spinner_copia.show()

        self.worker_copia = CopiaWorker(carpeta_origen)

        # Registrar el hilo en el gestor.
        thread_manager.add(self.worker_copia)
        self.worker_copia.terminado.connect(self.copia_finalizada)
        self.worker_copia.start()

    def copia_finalizada(self, mensaje):
        self.spinner_copia.movie.stop()
        self.spinner_copia.close()

        if mensaje == '':
            return

        ancho, alto = self.analizar_mensaje(mensaje)
        num_copiados = alto
        ancho = min(500, 7 * ancho)
        alto = min(600, 18 * alto)

        if mensaje:
            dlg = ScrollableMessageBox(f"Copia de Archivos: {num_copiados} archivos copiados", mensaje)
        else:
            dlg = ScrollableMessageBox("Copia de Archivos", "No se pudo realizar la copia.")
        dlg.resize(ancho, alto)
        dlg.exec_()

        if num_copiados > 0:
            self.spinner_fotos = SpinnerOverlay(self, "Generando el mapa...")
            self.spinner_fotos.show()

            self.worker_mapa_copia = MapaWorker()

            # Registrar el hilo en el gestor.
            thread_manager.add(self.worker_mapa_copia)

            self.worker_mapa_copia.pendientes_actualizados.connect(self.bridge._reenviar_pendientes)
            self.worker_mapa_copia.terminado.connect(self.mapa_finalizado)
            self.worker_mapa_copia.start()

    def mapa_finalizado(self):
        self.spinner_fotos.movie.stop()
        self.spinner_fotos.close()
        self.mostrar_mapa_normal()
        QMessageBox.information(self, "Mapa actualizado", "El mapa ha sido generado correctamente.")

        config_manager.settings.setValue("Estado/mapa_generado", "True")
        config_manager.settings.sync()        

        self.set_mapa_habilitado(True)

        self.contar_pendientes()
        self.contar_clasificados()

    def mostrar_mapa_normal(self):
        self.limpiar_datos()
        self.view.load(QUrl.fromLocalFile(os.path.abspath(f"{get_ruta_mapa_fotos_html()}")))

    def mostrar_mapa_provincias(self):
        self.limpiar_datos()
        self.view.load(QUrl.fromLocalFile(os.path.abspath(f"{get_ruta_mapa_provincias_html()}")))

    def limpiar_datos(self):
        # Limpiamos los datos de la etiqueta de de los datos del listado,
        #   la tabla, y el archivo que se ve en el visor de archivos, antes
        #   de cambiar de mapa.
        self.labelFechaListado.setText("")
        self.tableWidget.setRowCount(0)
        # Limpiar imagen previa.
        self.labelVisor.clear()
        self.mpv_container.show()

    def modificar_ubicacion(self):
        from componentes.dialogo_modificar_nombre_carpeta_con_mapa import DialogoModificarNombreCarpetaMapa

        dlg = DialogoModificarNombreCarpetaMapa(self)
        dlg.generarMapaManual.connect(self.generar_mapas_desde_modificar_carpeta)
        if dlg.exec_() != QDialog.Accepted:
            return
        
    def generar_mapas_desde_modificar_carpeta(self):
        self.generar_mapa_manual()
        self.iniciar_generacion_mapa_grupos()
        
    def crear_ubicacion(self):
        from componentes.dialogo_crear_carpeta_con_mapa import DialogoCrearCarpetaConMapa

        dlg = DialogoCrearCarpetaConMapa(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        
        QMessageBox.information(self, "Carpeta creada", "La carpeta se ha creado correctamente.")

    # ============================================================
    # OPCIONES DEL GESTOR DE GRUPOS
    # ============================================================
    def gestor_de_grupos(self):
        carpetas_pc = self.gestor.obtener_carpetas()

        if not carpetas_pc:
            print("No se detectaron carpetas para mostrar en el grupo.")
            return
        
        ventana = DialogoGestionGrupos(self.gestor, carpetas_pc)

        if ventana.exec_() == QDialog.Accepted:
            self.iniciar_generacion_mapa_grupos()

    def mostrar_mapa_grupo(self):
        self.limpiar_datos()
        self.view.load(QUrl.fromLocalFile(os.path.abspath(f"{get_ruta_mapa_grupos_html()}")))

    def iniciar_generacion_mapa_grupos(self):
        # 1. Mostrar el Spinner bloqueando la ventana actual.
        self.spinner_grupos = SpinnerOverlay(self, "Generando mapa de grupos...")
        self.spinner_grupos.show()

        with open(ruta_json_unico(), "r", encoding="utf-8") as f:
                self.fotos = json.load(f)

        # 2. Configurar el Hilo y el Worker
        self.hilo_mapa = QThread()
        salida_ruta = get_ruta_mapa_grupos_html()

        self.worker_mapa_grupos = MapaGruposWorker(self.gestor, self.fotos, salida_ruta)
        self.worker_mapa_grupos.moveToThread(self.hilo_mapa)

        # Añadimos el hilo de 'hilo_mapa' al gestor de hilos
        thread_manager.add(self.hilo_mapa)

        # 3. Conectar señales del ciclo de vida del hilo
        self.hilo_mapa.started.connect(self.worker_mapa_grupos.procesar)
        self.worker_mapa_grupos.finalizado.connect(self.on_mapa_grupos_listo)
        self.worker_mapa_grupos.error.connect(self.on_mapa_grupos_error)

        # Limpieza de memoria al terminar
        self.worker_mapa_grupos.finalizado.connect(self.hilo_mapa.quit)
        self.worker_mapa_grupos.error.connect(self.hilo_mapa.quit)
        self.worker_mapa_grupos.finalizado.connect(self.worker_mapa_grupos.deleteLater)
        self.worker_mapa_grupos.error.connect(self.worker_mapa_grupos.deleteLater)
        self.hilo_mapa.finished.connect(self.hilo_mapa.deleteLater)

        # 4. Arrancar el hilo en segundo plano
        self.hilo_mapa.start()

    def on_mapa_grupos_listo(self, ruta_salida):
        # Ocultar el spinner en el hilo principal
        self.spinner_grupos.hide()

        QMessageBox.information(self, "Gestor de Grupos", "Mapa de grupo generado correctamente.")
        self.mostrar_mapa_grupo()

    def on_mapa_grupos_error(self, mensaje_error):
        # Ocultar el spinner en el hilo principal
        self.spinner_grupos.hide()

        QMessageBox.warning(self, "Error Gestor de Grupos", mensaje_error)

    # ============================================================
    # CLASIFICAR ARCHIVOS
    # ============================================================
    def clasificar_archivos(self):
        # El usuario elige una carpeta y se lanza la clasificación.
        ultima_carpeta = settings.value("General/ultima_origen")
        carpeta = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta para clasificar", ultima_carpeta)
        if not carpeta:
            return
        
        # 1️⃣ Obtener lista de archivos
        archivos = obtener_archivos(carpeta)
        total = len(archivos)

        if total == 0:
            QMessageBox.warning(self, "Sin archivos", "No se encontraron archivos para clasificar.")
            return
        
        # 2️⃣ Mostrar diálogo de selección
        dlg = DialogoSeleccionCantidad(total, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        
        seleccion = dlg.obtener_resultado()

        # 3️⃣ Pasar parámetros al Bridge
        self.bridge.iniciar_clasificacion(
            carpeta,
            seleccion["modo"],
            seleccion["inicio"],
            seleccion["fin"]
            )
        
        config_manager.settings.setValue("Estado/ultimo_intervalo", f"{seleccion['inicio']}-{seleccion['fin']}")
        config_manager.settings.sync()

    # ============================================================
    # CLASIFICAR PENDIENTES
    # ============================================================
    def clasificar_pendientes(self):
        self.todos_clasificados = False

        # 1️⃣ Actualizar contador de pendientes
        self.bridge.cargar_pendientes()

        # 2️⃣ Ruta de la carpeta de pendientes (Sin_GPS)
        ruta_pendientes = os.path.join(get_ruta_principal(), "(Sin_GPS)(Sin_GPS)(0000-00)")

        if not os.path.isdir(ruta_pendientes):
            QMessageBox.warning(self, "Pendientes", f"No existe la carpeta de pendientes:\n{ruta_pendientes}")
            return
        
        # 3️⃣ Decirle al Bridge que esa es la carpeta actual
        self.bridge.recibirRuta(ruta_pendientes)

    def contar_pendientes(self):
        data = cargar_json_unico(ruta_json_unico())
        total_pendientes = data["stats"]["total_pendientes"]
        self.actualizar_menu_pendientes(total_pendientes)

    def cargar_clasificados(self):
        self.actionPrincipal.setEnabled(True)
        self.actionClasificacion.setEnabled(False)
        self.actionEstadistica.setEnabled(True)
        
        self.todos_clasificados = True
        self.tamano_grande = True
        self.labelCarpetaOrigen.setText("Todos los clasificados")

        # Cambiar al tab de clasificación
        self.stackedWidget.setCurrentIndex(1)

        self.bridge.set_vista(1)

        self.cambiarTamañoMiniaturas()

    def contar_clasificados(self):
        data = cargar_json_unico(ruta_json_unico())
        total_clasificados = data["stats"]["total_clasificados"]
        self.actualizar_menu_clasificados(total_clasificados)

    # ============================================================
    # MENÚ CONTEO CLASIFICADOS Y PENDIENTES
    # ============================================================
    def actualizar_menu_pendientes(self, total):
        self.actionPendientes.setText(f'Pendientes ({total})')
        self.actionPendientes.setEnabled(total > 0)

    def actualizar_menu_clasificados(self, total):
        self.actionClasificados.setText(f'Clasificados ({total})')
        self.actionClasificados.setEnabled(total > 0)

    # ============================================================
    # CONFIGURACIÓN
    # ============================================================
    def settings_form(self):
        dlg_settings = ConfigDialog()
        
        if dlg_settings.exec_():
            cfg = config_manager.load_config()

            # Convertir mapa_generado a booleano
            mapa_ok = cfg["mapa_generado"] == "True"

            # Actualizar la interfaz
            self.set_mapa_habilitado(mapa_ok)

    def iniciar_config_ini(self):
        if os.path.exists("config.ini"):
            return
        
        drivers = ConfigDialog.get_windows_drivers(self)
        unidad = drivers[0]
        
        data = {
            "origen": unidad,
            "destino": unidad,
            "unidad": unidad,
            "pantalla": "0",
            "ultimo_intervalo": "0-0",
            "mapa_generado": "True",
            "ultima_origen": unidad,
            "ultima_destino": unidad,
            "correo": "",
            "password": "",
            "autodiagnostico_activar": "False",
            "autodiagnostico_cantidad": "0",
            "autodiagnostico_unidad": "dias",
            "autodiagnostico_ultima": "0",
        }

        config_manager.save_config(data)

    # ============================================================
    # AUTODIAGNOSTICO
    # ============================================================
    def iniciar_autodiagnostico_programado(self):
        if toca_ejecutar():
            self.abrir_autodiagnostico()

    def abrir_autodiagnostico(self):
        dlg = DialogoAutodiagnostico(
            ruta_json_unico(), 
            get_ruta_principal()
        )
        
        dlg.cerrado.connect(self.comprobar_mapa_autodiagnostico)
        dlg.exec_()

    def comprobar_mapa_autodiagnostico(self):
        mapa_ok = settings.value("Estado/mapa_generado") == "True"
        self.set_mapa_habilitado(mapa_ok)

    # ============================================================
    # Gestión de backup
    # ============================================================
    def abrir_backup_dialog(self):
        dlg = BackupDialog()

        dlg.cerrado.connect(self.comprobar_mapa_autodiagnostico)
        dlg.exec_()

    def guardar_json_backup(self, data, archivo):
        carpeta = os.path.join(get_ruta_backup(), "copia_seguridad")
        os.makedirs(carpeta, exist_ok=True)

        ruta = os.path.join(carpeta, archivo)

        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)

    # ============================================================
    # Backup completo: Exportación - Importación
    # ============================================================
    def iniciar_backup_completo(self):
        self.dialogo_transferencia = DialogoTransferencia(self)
        self.dialogo_transferencia.btn_exportar.setEnabled(True)
        self.dialogo_transferencia.btn_importar.setEnabled(True)
        
        self.dialogo_transferencia.exportarSolicitado.connect(self.iniciar_exportacion)
        self.dialogo_transferencia.importarSolicitado.connect(self.iniciar_importacion)
        self.dialogo_transferencia.cancelarSolicitado.connect(self.cancelar_transferencia)
        self.dialogo_transferencia.exec_()

    def iniciar_exportacion(self, archivo_destino):
        self.hilo_exportacion = QThread()

        self.worker_exportacion = ExportadorBiblioteca(
            get_ruta_principal(),
            ruta_json_unico(),
            ruta_cache_json_geocoding(),
            ruta_json_grupos(),
            get_ruta_miniaturas(),
            archivo_destino
        )

        self.worker_actual = self.worker_exportacion

        self.worker_exportacion.moveToThread(self.hilo_exportacion)
        
        self.hilo_exportacion.started.connect(self.worker_exportacion.run)
        
        self.worker_exportacion.progreso_metadatos.connect(self.dialogo_transferencia.actualizar_metadatos)
        self.worker_exportacion.progreso_miniaturas.connect(self.dialogo_transferencia.actualizar_miniaturas)
        self.worker_exportacion.progreso_fotos.connect(self.dialogo_transferencia.actualizar_fotos)
        self.worker_exportacion.progreso_compresion.connect(self.dialogo_transferencia.actualizar_comprension)
        self.worker_exportacion.archivo_actual.connect(self.dialogo_transferencia.actualizar_archivo)
        self.worker_exportacion.tiempo_restante.connect(self.dialogo_transferencia.actualizar_tiempo)

        self.worker_exportacion.estado.connect(self.dialogo_transferencia.actualizar_estado)
        
        self.worker_exportacion.finalizado.connect(self.exportacion_finalizada)
        self.worker_exportacion.finalizado.connect(self.worker_exportacion.deleteLater)
        self.worker_exportacion.finalizado.connect(self._limpiar_exportacion)
        self.hilo_exportacion.finished.connect(self.hilo_exportacion.deleteLater)

        self.hilo_exportacion.start()

    def iniciar_importacion(self, archivo_fbk):
        self.hilo_importacion = QThread()

        self.worker_importacion = ImportadorBiblioteca(
            get_ruta_principal(),
            ruta_json_unico(),
            ruta_cache_json_geocoding(),
            ruta_json_grupos(),
            get_ruta_miniaturas(),
            archivo_fbk
        )

        self.worker_actual = self.worker_importacion

        self.worker_importacion.moveToThread(self.hilo_importacion)

        self.hilo_importacion.started.connect(self.worker_importacion.run)

        self.worker_importacion.progreso_descompresion.connect(self.dialogo_transferencia.actualizar_descomprension)
        self.worker_importacion.progreso_fotos.connect(self.dialogo_transferencia.actualizar_fotos)
        self.worker_importacion.progreso_metadatos.connect(self.dialogo_transferencia.actualizar_metadatos)
        self.worker_importacion.progreso_miniaturas.connect(self.dialogo_transferencia.actualizar_miniaturas)
        self.worker_importacion.tiempo_restante.connect(self.dialogo_transferencia.actualizar_tiempo)
        self.worker_importacion.archivo_actual.connect(self.dialogo_transferencia.actualizar_archivo)

        self.worker_importacion.estado.connect(self.dialogo_transferencia.actualizar_estado)

        self.worker_importacion.finalizado.connect(self.importacion_finalizada)
        self.worker_importacion.finalizado.connect(self.worker_importacion.deleteLater)
        self.worker_importacion.finalizado.connect(self._limpiar_importacion)
        self.hilo_importacion.finished.connect(self.hilo_importacion.deleteLater)

        self.hilo_importacion.start()

    def exportacion_finalizada(self, ok, mensaje):
        self.dialogo_transferencia.habilitar_botones(True)        
        if mensaje == "CANCELADO":
            QMessageBox.information(self, "Exportación", "Operación cancelada por el usuario.")
            self.dialogo_transferencia.inicializando_barras_label()
            return
        
        if ok:
            QMessageBox.information(self, "Exportación", "Biblioteca exportada correctamente.")

        else:
            QMessageBox.critical(self, "Error", mensaje)

    def importacion_finalizada(self, ok, mensaje):
        self.dialogo_transferencia.habilitar_botones(True)        
        if mensaje == "CANCELADO":
            QMessageBox.information(self, "Importación", "Operación cancelada por el usuario.")
            self.dialogo_transferencia.inicializando_barras_label()
            return
        
        if ok:
            self.bridge.recargar_datos()

            self.generar_mapa_manual()
            self.iniciar_generacion_mapa_grupos()

            QMessageBox.information(self, "Importación", "Biblioteca importada correctamente.")

        else:
            QMessageBox.critical(self, "Error", mensaje)

    def _limpiar_exportacion(self, *args):
        if self.hilo_exportacion:
            self.hilo_exportacion.quit()
            self.hilo_exportacion.wait()

        self.worker_actual = None
        self.worker_exportacion = None
        self.hilo_exportacion = None

    def _limpiar_importacion(self, *args):
        if self.hilo_importacion:
            self.hilo_importacion.quit()
            self.hilo_importacion.wait()

        self.worker_actual = None
        self.worker_importacion = None
        self.hilo_importacion = None

    def cancelar_transferencia(self):
        if not self.worker_actual:
            return
        
        self.worker_actual.cancelar()

        self.dialogo_transferencia.actualizar_estado("Cancelando...")

        self.dialogo_transferencia.modo_cancelando()

    # ============================================================
    # Abrir cuadro de diálogo de gestor de provincias
    # ============================================================
    def abrir_provincias(self):
        dlg = DialogoProvincias(ruta_cache_json_geocoding())
        dlg.exec_()

    # ============================================================
    # UTILIDADES
    # ============================================================
    @staticmethod
    def analizar_mensaje(message):
        lineas = message.splitlines()
        num_lineas = len(lineas)
        longitud_maxima = max((len(linea) for linea in lineas), default=0)
        return longitud_maxima, num_lineas

    def closeEvent(self, e):
        exportando = (self.hilo_exportacion is not None and self.hilo_exportacion.isRunning())
        importando = (self.hilo_importacion is not None and self.hilo_importacion.isRunning())

        if exportando or importando:
            QMessageBox.warning(self, "Operación activa", "Debes cancelar o esperar a que termine.")

            e.ignore()
            return
        
        reply = QMessageBox.question(
            self, "Confirmar salida",
            "¿Estás seguro de salir de la app?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            thread_manager.stop_all()
            thread_manager.clear()
            data = cargar_json_unico(ruta_json_unico())
            data_geocoding = cargar_cache()
            data_grupos = GestorGrupos._cargar_grupos(None)
            self.guardar_json_backup(data, "archivos_unificados_backup.json")
            self.guardar_json_backup(data_geocoding, "geocoding_backup.json")
            self.guardar_json_backup(data_grupos, "grupos_backup.json")
            super().closeEvent(e)
            
            QApplication.quit()
        else:
            e.ignore()

    # ============================================================
    # CONEXIONES DE SEÑALES
    # ============================================================
    def signs_controls(self):
        self.tableWidget.itemClicked.connect(self.mostrar_foto)
        self.tableWidget.currentItemChanged.connect(self.mostrar_foto)
        self.tableWidget.cellDoubleClicked.connect(self.ver_video)

        self.button_sel_multiple.clicked.connect(self.columna_seleccion)

        self.actionDesde_Movil.triggered.connect(self.select_movil)

        self.actionClasificar.triggered.connect(self.clasificar_archivos)

        self.actionPendientes.triggered.connect(self.clasificar_pendientes)
        self.actionClasificados.triggered.connect(self.cargar_clasificados)

        self.actionConfiguracion.triggered.connect(self.settings_form)
        self.actionAutodiagnostico.triggered.connect(self.abrir_autodiagnostico)

        self.actionBackup.triggered.connect(self.abrir_backup_dialog)

        self.actionSalir_3.triggered.connect(self.close)

        self.actionMapa_Fotos.triggered.connect(self.mostrar_mapa_normal)
        self.actionMapa_de_Provincias.triggered.connect(self.mostrar_mapa_provincias)
        self.actionMapa_Grupo.triggered.connect(self.mostrar_mapa_grupo)
        self.actionGenerar_Mapa_de_Grupos.triggered.connect(self.iniciar_generacion_mapa_grupos)
        self.actionGenera_Mapa_de_Fotos.triggered.connect(self.generar_mapa_manual)

        self.actionGestion_Grupo.triggered.connect(self.gestor_de_grupos)

        self.actionModificar_Ubicacion.triggered.connect(self.modificar_ubicacion)
        self.actionCrear_Ubicacion.triggered.connect(self.crear_ubicacion)

        self.actionProvincias.triggered.connect(self.abrir_provincias)

        self.actionPrincipal.triggered.connect(lambda: self.cambiar_vista(0))
        self.actionClasificacion.triggered.connect(lambda: self.cambiar_vista(1))
        self.actionEstadistica.triggered.connect(lambda: self.cambiar_vista(2))

        self.actionBiblioteca.triggered.connect(self.iniciar_backup_completo)

        self.button_generar_mapa.clicked.connect(self.generar_mapa_manual)

        self.button_sel_multiple.marcarTodos.connect(
            lambda: self.checked_unchecked_all_checkbox(
                False, self.tableWidget, 0, self.tableWidget.rowCount(), True
            )
        )
        self.button_sel_multiple.desmarcarTodos.connect(
            lambda: self.checked_unchecked_all_checkbox(
                False, self.tableWidget, 0, self.tableWidget.rowCount(), False
            )
        )

        # ------------------------------
        # SEÑALES DE VISTA CLASIFICACION
        # ------------------------------
        self.btnMiniaturas.clicked.connect(lambda: self.cambiarTamañoMiniaturas())
        self.btnLista.clicked.connect(lambda: self.setLista())

        self.tableClasificacion.cellDoubleClicked.connect(self.ver_video)

        self.btnCopiarClasificacion.clicked.connect(lambda: self.bridge.accion("copiar", None, None))
        self.btnMoverClasificacion.clicked.connect(lambda: self.bridge.accion("mover", None, None))
        self.btnBorrarClasificacion.clicked.connect(lambda: self.bridge.accion("borrar", None, None))
        self.btnCompartirClasificacion.clicked.connect(lambda: self.bridge.accion("compartir", None, None))
        
        self.btnSeleccionarClasificacion.clicked.connect(self.seleccion_multiple_clasificacion)

def main():
    app = QApplication(sys.argv)
    ventana = MapaWindow()
    ventana.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
