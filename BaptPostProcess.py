# -*- coding: utf-8 -*-
"""
BaptPostProcess.py
Génère un programme G-code à partir des opérations du projet CAM
"""
import importlib
import os

import BaptOrigin
import FreeCAD as App  # type: ignore
from PySide import QtGui, QtCore  # type: ignore

from BaptCamProject import CamProject
from BaptPreferences import BaptPreferences
from Gui.CamProjectTaskPanel import PostProcessorTaskPanel
from BasePostPro import BasePostPro
from Op import AdaptativeOp, BaseOp, DrillOp, OpContournage, OpSurfacage, PocketOp, SpiraleOp
from Op.PathOp import pathOp
import BaptUtilities as BaptUtils

REGEX_VAR = rf"{BaptPreferences().regex_var}"


def isOp(obj) -> bool:
    """
    Retourne True si obj est une opération d'usinage (ContournageCycle, DrillOperation, etc.).
    """
    # if hasattr(obj, 'Proxy') and hasattr(obj.Proxy, 'Type') and obj.Proxy.Type in [
    #         'ContournageCycle', 'DrillOperation', 'Surfacage', 'Path', 'PocketOperation', 'AdaptativeOperation']:
    #     return True
    if hasattr(obj, 'Proxy') and isinstance(obj.Proxy, BaseOp.baseOp):
        return True
    return False


def list_machining_operations(obj):
    """
    Parcourt récursivement toute l'arborescence de obj (Group, enfants, etc.)
    et retourne la liste de tous les objets d'usinage (ContournageCycle, DrillOperation, etc.).
    """

    ops = []
    if isOp(obj):
        ops.append(obj)
    elif hasattr(obj, 'LinkedObject'):
        linked_obj = obj.LinkedObject
        if linked_obj and isOp(linked_obj):
            # ops.extend(list_machining_operations(linked_obj))
            ops.append(obj)
    # Parcours récursif des groupes/enfants
    if hasattr(obj, 'Group') and obj.Group:
        for child in obj.Group:
            ops.extend(list_machining_operations(child))
    # evite les doublons
    unique_ops = []
    for op in ops:
        if op not in unique_ops:
            unique_ops.append(op)
    ops = unique_ops
    return ops


def generate_gcode_for_ops(ops, cam_project=None, Postpro=BasePostPro):
    """
    Génère le G-code à partir d'une liste ordonnée d'opérations (ops).
    Semblable à generate_gcode mais prend une liste explicite d'objets.
    """
    gcode_lines = [Postpro.writeHeader()]

    current_tool = None
    current_Coolant = None
    last_op = None  # Dernière opération traitée (pour la transition)
    current_origin = None

    blockForm = Postpro.blockForm(cam_project.Proxy.getStock(cam_project))
    gcode_lines.append(blockForm)

    for obj in ops:
        if hasattr(obj, 'LinkedObject'):
            linked_obj = obj.LinkedObject
            if linked_obj and isOp(linked_obj):
                obj = linked_obj

        # Gestion Outils
        if not hasattr(obj, 'Proxy'):
            continue
        tool = getattr(obj, 'Tool', None)
        if tool is None:
            App.Console.PrintWarning(f"L'opération {obj.Label} n'a pas d'outil associé !\n")
            gcode_lines.append(Postpro.writeComment(f"Skipping operation {obj.Label} due to missing tool."))
            continue
        if current_tool != tool:
            tool_change_code = Postpro.toolChange(tool, cam_project)
            gcode_lines.append(tool_change_code)

            current_tool = tool
        elif last_op is not None:
            # Même outil, transition entre opérations : dégagement Z puis rapide XY
            retract_z = 100  # TODO: remplacer par la hauteur de dégagement réelle du projet CAM
            gcode_lines.append(Postpro.writeComment(f"Transition vers {obj.Label}"))
            gcode_lines.append(f"G0 Z{retract_z}")

        coolantMode = getattr(obj, 'CoolantMode', 'Off')
        if current_Coolant != coolantMode:
            coolant_change_code = Postpro.coolantChange(coolantMode)
            gcode_lines.append(coolant_change_code)
            current_Coolant = coolantMode

        # Gestion de l'origine
        origin = getattr(obj, 'AttachmentSupport', None)
        App.Console.PrintMessage(f"AttachmentSupport: {obj}\n")
        App.Console.PrintMessage(f"AttachmentSupport: {origin[0]}\n")
        if origin is not None:
            origin = origin[0][0]
            if current_origin != origin:
                current_origin = origin
                gcode_lines.append(Postpro.writeComment(f"Changement d'origine vers: {origin.Label}-{origin.OriginNumber}"))
                gcode_lines.append(f"{origin.OriginNumber}")

        Gcode = obj.Proxy.getGcode(obj)

        # --- Surfacage ---
        if isinstance(obj.Proxy, OpSurfacage.Surfacage) and hasattr(obj, 'Shape'):

            gcode_lines.append(Postpro.writeComment(f"Surfacage: {obj.Label}"))

            gcode_lines.append(Gcode)

        # --- Contournage ---
        elif isinstance(obj.Proxy, OpContournage.ContournageCycle) and hasattr(obj, 'Shape'):
            transformed = Postpro.transformGCode(Gcode)
            gcode_lines.append(Postpro.writeComment(f"Contournage operation: {obj.Label}"))

            gcode_lines.append(transformed)
            # gcode_lines.append(obj.Gcode)

        # --- Perçage ---
        elif isinstance(obj.Proxy, DrillOp.DrillOperation):

            feed = getattr(obj, 'FeedRate', None).Value
            safe_z = getattr(obj, 'SecurePlane').Value
            final_z = getattr(obj, 'FinalDepth', -5.0).Value
            cycle = getattr(obj, 'CycleType', "Simple")

            gcode_lines.append(Postpro.writeComment(f"Perçage: {obj.Label}"))
            points = []
            if hasattr(obj, 'DrillGeometry'):
                geom = obj.DrillGeometry
                if geom and hasattr(geom, 'DrillPositions'):
                    points = geom.DrillPositions
            if cycle == "Simple":
                gcode_lines.append(f"{Postpro.writeComment('Cycle: G81 - Simple')}")
                gcode_lines.append(Postpro.G81(obj))

            elif cycle == "Peck":
                commentaire = Postpro.writeComment("Cycle: G83 - Perçage par reprise")
                gcode_lines.append(commentaire)
                gcode_lines.append(Postpro.G83(obj))

            elif cycle == "DeepHole":
                commentaire = Postpro.writeComment("Cycle: DeepHole - perçage profond")
                gcode_lines.append(commentaire)
                gcode_lines.append(Postpro.transformGCode(Gcode))

            elif cycle == "Tapping":
                commentaire = Postpro.writeComment("Cycle: G84 - Taraudage")
                gcode_lines.append(commentaire)
                gcode_lines.append(Postpro.G84(obj))

            elif cycle == "Boring":
                commentaire = Postpro.writeComment("Cycle: G85 - Alésage")
                gcode_lines.append(commentaire)
                for pt in points:
                    gcode_lines.append(f"G0 X{pt.x:.3f} Y{pt.y:.3f} Z{safe_z:.3f}")
                    gcode_lines.append(f"G85 X{pt.x:.3f} Y{pt.y:.3f} Z{final_z:.3f} R{safe_z:.3f} F{feed}")
                    gcode_lines.append("G80")
            elif cycle == "Reaming":
                gcode_lines.append("(Cycle: G85 - Alésage/finition)")
                commentaire = Postpro.writeComment("Cycle: Contournage personnalisé")
                gcode_lines.append(commentaire)
                for pt in points:
                    gcode_lines.append(f"G0 X{pt.x:.3f} Y{pt.y:.3f} Z{safe_z:.3f}")
                    gcode_lines.append(f"G85 X{pt.x:.3f} Y{pt.y:.3f} Z{final_z:.3f} R{safe_z:.3f} F{feed}")
                    gcode_lines.append("G80")

            elif cycle == "Contournage":
                commentaire = Postpro.writeComment("Cycle: Contournage personnalisé")
                gcode_lines.append(commentaire)
                gcode_lines.append(Postpro.transformGCode(Gcode))

        elif isinstance(obj.Proxy, pathOp):
            gcode_lines.append(Postpro.writeComment(f"Path operation: {obj.Label}"))
            gcode_lines.append(Postpro.transformGCode(Gcode))

        elif isinstance(obj.Proxy, AdaptativeOp.AdaptativeOp):
            gcode_lines.append(Postpro.writeComment(f"Adaptative operation: {obj.Label}"))
            gcode_lines.append(Postpro.transformGCode(Gcode))

        elif isinstance(obj.Proxy, PocketOp.PocketOperation):
            gcode_lines.append(Postpro.writeComment(f"Pocket operation: {obj.Label}"))
            gcode_lines.append(Postpro.transformGCode(Gcode))

        elif isinstance(obj.Proxy, SpiraleOp.SpiraleOp):
            gcode_lines.append(Postpro.writeComment(f"Spirale operation: {obj.Label}"))
            gcode_lines.append(Postpro.transformGCode(Gcode))

        else:
            gcode_lines.append('M30')  # code de fin de programme
            gcode_lines.append(Postpro.writeComment(f"Opération non prise en charge: {obj.Label} (Class: {obj.Proxy.__class__.__name__})"))

        last_op = obj

    gcode_lines.append(Postpro.writeFooter())

    gcode = '\n'.join(gcode_lines)
    return Postpro.addLineNumbers(gcode)


def postprocess_gcode():
    doc = App.ActiveDocument
    if not doc:
        App.Console.PrintError("Aucun document actif !\n")
        return
    # Chercher le projet CAM principal
    # TODO find the active cam project
    cam_project = None
    # for obj in doc.Objects:
    #     if hasattr(obj, 'Proxy') and hasattr(obj.Proxy, 'Type') and isinstance(obj.Proxy, CamProject):
    #         cam_project = obj
    #         break
    cam_project = BaptUtils.getActiveCamProject()
    if not cam_project:
        App.Console.PrintError("Aucun projet CAM trouvé !\n")
        return

    dlg = PostProcessDialog(cam_project)
    dlg.exec_()

    # gcode = generate_gcode(cam_project)
    # # Demander où sauvegarder le fichier
    # prefs = BaptPreferences()
    # filename, _ = QtGui.QFileDialog.getSaveFileName(None, "Enregistrer le G-code", prefs.getGCodeFolderPath(), "Fichiers G-code (*.nc *.gcode *.tap);;Tous les fichiers (*)")
    # if not filename:
    #     App.Console.PrintMessage("Sauvegarde annulée.\n")
    #     return
    # try:
    #     with open(filename, 'w') as f:
    #         f.write(gcode)
    #     App.Console.PrintMessage(f"G-code généré et sauvegardé dans : {filename}\n")

    # except Exception as e:
    #     App.Console.PrintError(f"Erreur lors de la sauvegarde du G-code : {str(e)}\n")


class PostProcessDialog(QtGui.QDialog):
    """
    Dialog qui liste les opérations, permet checkbox + réordonner (Up/Down),
    et génère le G-code pour la sélection ordonnée.
    """

    def __init__(self, cam_project, parent=None):
        super(PostProcessDialog, self).__init__(parent)
        self.setWindowTitle("PostProcess - Sélection des opérations")
        self.resize(600, 400)
        self.cam_project = cam_project

        # Disposition principale avec un splitter gauche/droite
        main_layout = QtGui.QHBoxLayout(self)
        splitter = QtGui.QSplitter(QtCore.Qt.Horizontal, self)
        main_layout.addWidget(splitter)

        # Panneau gauche: liste d'opérations + contrôles
        leftPane = QtGui.QWidget()
        leftLayout = QtGui.QVBoxLayout(leftPane)

        # Liste des opérations avec items checkables + drag & drop
        self.listWidget = QtGui.QListWidget(self)
        self.listWidget.setSelectionMode(QtGui.QAbstractItemView.SingleSelection)
        self.listWidget.setDragDropMode(QtGui.QAbstractItemView.InternalMove)
        self.listWidget.setDefaultDropAction(QtCore.Qt.MoveAction)
        self.listWidget.setDragEnabled(True)
        self.listWidget.setAcceptDrops(True)
        # Intercepter le drop pour mettre à jour l'ordre dans le projet
        _orig_dropEvent = self.listWidget.dropEvent

        def _on_drop(event):
            _orig_dropEvent(event)
            self.updateOrder()
        self.listWidget.dropEvent = _on_drop
        leftLayout.addWidget(self.listWidget)

        # Boutons Up/Down sous la liste
        btn_layout = QtGui.QHBoxLayout()
        self.upBtn = QtGui.QPushButton("Up", self)
        self.downBtn = QtGui.QPushButton("Down", self)
        btn_layout.addWidget(self.upBtn)
        btn_layout.addWidget(self.downBtn)
        btn_layout.addStretch(1)
        leftLayout.addLayout(btn_layout)

        # Checkbox: ouvrir le pgm dans un éditeur après création
        self.openInEditorCheck = QtGui.QCheckBox("Ouvrir le programme dans un éditeur de texte après génération", self)
        self.openInEditorCheck.setChecked(True)
        leftLayout.addWidget(self.openInEditorCheck)

        # Boutons en bas
        bottom_layout = QtGui.QHBoxLayout()
        self.generateBtn = QtGui.QPushButton("Générer & Sauvegarder", self)
        self.cancelBtn = QtGui.QPushButton("Annuler", self)
        bottom_layout.addWidget(self.generateBtn)
        bottom_layout.addWidget(self.cancelBtn)
        leftLayout.addLayout(bottom_layout)

        splitter.addWidget(leftPane)

        # Panneau droit: paramètres PostProcessor (réutilise PostProcessorTaskPanel)
        self.postProcPanel = PostProcessorTaskPanel(self.cam_project)
        splitter.addWidget(self.postProcPanel.getForm())

        # Répartition des tailles
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        # Connects
        self.upBtn.clicked.connect(self.move_item_up)
        self.downBtn.clicked.connect(self.move_item_down)
        self.generateBtn.clicked.connect(self.on_generate)
        self.cancelBtn.clicked.connect(self.reject)

        self.populate_list()

    def populate_list(self):
        self.listWidget.clear()
        groupeOps = self.cam_project.Proxy.getOperationsGroup(self.cam_project)

        ops = list_machining_operations(groupeOps)
        for op in ops:
            displayText = f"{op.Label} {self._tool_label(op)}"
            item = QtGui.QListWidgetItem(displayText)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsSelectable | QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsDragEnabled)
            item.setCheckState(QtCore.Qt.Checked if op.Active else QtCore.Qt.Unchecked)
            item.setData(QtCore.Qt.UserRole, op.Name)  # stocke le Name (string) pour survivre au drag & drop
            self.listWidget.addItem(item)
            # set icon for the operation
            try:
                icon = self._icon_for_op(op)
                if not icon.isNull():
                    item.setIcon(icon)
            except Exception:
                pass

    def _tool_label(self, op):
        """Retourne une petite chaîne descriptive de l'outil associé à l'opération."""
        try:
            tool_name = op.Tool.Label
            tool_id = getattr(op.Tool, "Id", None)
            if tool_name and tool_id is not None:
                return f"{tool_name} (T{tool_id})"
            if tool_name:
                return tool_name
            if tool_id is not None:
                return f"T{tool_id}"
        except Exception:
            pass
        return "—"

    def _icon_for_op(self, op):
        """
        Retourne un QtGui.QIcon pour l'opération `op`.
        Essaie plusieurs sources (ViewObject.getIcon, ViewObject.Icon), puis un mapping par type.
        """
        try:
            # attempt: ViewObject.getIcon() returns a path or QIcon-compatible value
            vo = getattr(op, "ViewObject", None)
            if vo:
                try:
                    iconpath = vo.getIcon()
                    if iconpath:
                        return QtGui.QIcon(iconpath)
                except Exception:
                    pass
                # some viewproviders expose an 'Icon' attribute
                ico = getattr(vo, "Icon", None)
                if ico:
                    return QtGui.QIcon(ico)
        except Exception:
            pass
        # fallback mapping by Proxy.Type
        try:
            typ = getattr(op, "Proxy", None) and getattr(op.Proxy, "Type", "")
        except Exception:
            typ = ""
        mapping = {
            "Surfacage": ":/icons/Surface.svg",
            "ContournageCycle": ":/icons/Sketcher_Constraint.svg",
            "DrillOperation": ":/icons/drill.png",
        }
        if typ in mapping:
            return QtGui.QIcon(mapping[typ])
        # final fallback: empty icon
        return QtGui.QIcon()

    def updateOrder(self):
        # reorganise le groupeOperations dans le cam_project
        groupeOps = self.cam_project.Proxy.getOperationsGroup(self.cam_project)
        for r in range(self.listWidget.count()):
            item = self.listWidget.item(r)
            op = App.ActiveDocument.getObject(item.data(QtCore.Qt.UserRole))
            if op and op in groupeOps.Group:
                groupeOps.removeObject(op)
        for r in range(self.listWidget.count()):
            item = self.listWidget.item(r)
            op = App.ActiveDocument.getObject(item.data(QtCore.Qt.UserRole))
            if op:
                groupeOps.addObject(op)

    def move_item_up(self):
        row = self.listWidget.currentRow()
        if row > 0:
            item = self.listWidget.takeItem(row)
            self.listWidget.insertItem(row - 1, item)
            self.listWidget.setCurrentRow(row - 1)

            self.updateOrder()

    def move_item_down(self):
        row = self.listWidget.currentRow()
        if row < self.listWidget.count() - 1 and row >= 0:
            item = self.listWidget.takeItem(row)
            self.listWidget.insertItem(row + 1, item)
            self.listWidget.setCurrentRow(row + 1)

            self.updateOrder()

    def get_selected_ordered_ops(self):
        ops = []
        for i in range(self.listWidget.count()):
            item = self.listWidget.item(i)
            if item.checkState() == QtCore.Qt.Checked:
                op = App.ActiveDocument.getObject(item.data(QtCore.Qt.UserRole))
                if op:
                    ops.append(op)
        return ops

    def on_generate(self):
        ops = self.get_selected_ordered_ops()
        if not ops:
            QtGui.QMessageBox.warning(self, "Aucune opération", "Veuillez sélectionner au moins une opération.")
            return
        # load post processing module
        chemin_du_module = f"{BaptUtils.getPostProPath(self.cam_project.PostProcessor[0] + '.py')}"
        nom_du_module = os.path.splitext(os.path.basename(chemin_du_module))[0]
        App.Console.PrintMessage(f'{chemin_du_module}\n')
        App.Console.PrintMessage(f'{nom_du_module}\n')
        try:
            spec = importlib.util.spec_from_file_location(nom_du_module, chemin_du_module)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            pp = module.PostPro()
        except Exception as e:
            App.Console.PrintError(f"Erreur lors du chargement du module de post-traitement : {e}\n")
            QtGui.QMessageBox.critical(self, "Erreur", f"Impossible de charger le module de post-traitement:\n{e}")
            return
        gcode = generate_gcode_for_ops(ops, self.cam_project, pp)
        prefs = BaptPreferences()

        ext = getattr(module, 'Ext', "nc,gcode")
        filename, _ = QtGui.QFileDialog.getSaveFileName(self, "Enregistrer le G-code", prefs.getGCodeFolderPath(), f"Fichiers G-code (*.{ext});;Tous les fichiers (*)")
        if not filename:
            return
        try:
            with open(filename, 'w') as f:
                f.write(gcode)
            App.Console.PrintMessage(f"G-code généré et sauvegardé dans : {filename}\n")
            QtGui.QMessageBox.information(self, "Succès", "G-code généré et sauvegardé.")

            try:
                if self.openInEditorCheck.isChecked():
                    QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(filename))
            except Exception as e:
                App.Console.PrintWarning(f"Impossible d'ouvrir le fichier dans l'éditeur: {e}\n")

            self.accept()
        except Exception as e:
            App.Console.PrintError(f"Erreur lors de la sauvegarde du G-code : {str(e)}\n")
            QtGui.QMessageBox.critical(self, "Erreur", f"Impossible de sauvegarder le G-code:\n{e}")
