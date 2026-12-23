"""Open ReShiki drawings (.rsk) in the MoleditPy 2D editor, or paste them.

A .rsk file is ReShiki's document as JSON. The molecule is imported: atoms,
bonds, charges, radicals and wedge/hash stereo. Reaction arrows, text, shapes
and other figure content have no place in the editor and are skipped.

Edit > Paste from ReShiki (Ctrl+Alt+V) adds what ReShiki last copied to the
current drawing.
"""

import json
import logging
import math
import os
import sys
from collections import Counter

PLUGIN_NAME = "ReShiki Importer"
PLUGIN_VERSION = "0.5.3"
PLUGIN_AUTHOR = "HiroYokoyama"
PLUGIN_DESCRIPTION = (
    "Open ReShiki drawings (.rsk) in the 2D editor, or paste them from ReShiki "
    "with Ctrl+Alt+V, with their atoms, bonds, charges, radicals and wedge/hash stereo."
)
PLUGIN_CATEGORY = "Import"
PLUGIN_TAGS = ["File"]
PLUGIN_DEPENDENCIES = []
PLUGIN_OPTIONAL_DEPENDENCIES = []
PLUGIN_SUPPORTED_MOLEDITPY_VERSION = ">=5.0.0, <6.0.0"

EXTENSION = ".rsk"
# The newest ReShiki document version this importer was written against.
KNOWN_VERSION = 62
# MoleditPy's standard 2D bond length, in scene units.
BOND_LENGTH = 75.0
# ReShiki's default bond length, used when a drawing has no bonds to measure.
RESHIKI_BOND_LENGTH = 42.0

PASTE_SHORTCUT = "Ctrl+Alt+V"
# ReShiki's own clipboard format: the registered Windows format name and the
# macOS pasteboard type.
NATIVE_TYPE = "dev.reshiki.drawing"
# The same cap ReShiki puts on clipboard data.
CLIPBOARD_LIMIT = 64 * 1024 * 1024
# The native format as Qt names it; on Linux ReShiki also offers it as a MIME type.
_CLIPBOARD_FORMATS = (
    f'application/x-qt-windows-mime;value="{NATIVE_TYPE}"',
    NATIVE_TYPE,
    "application/x-reshiki-drawing+json",
)
# Where ReShiki has no native clipboard it copies the document as text.
_TEXT_PREFIXES = ("RESHIKI_DRAWING_V1\n", "MORUNO_DRAWING_V1\n")

WEDGE = 1
DASH = 2
_WEDGE_DISPLAYS = {"wedge", "hollow_wedge", "bold"}
_DASH_DISPLAYS = {"hash", "hashed"}
AROMATIC = "aromatic"
# ReShiki bond orders MoleditPy cannot draw, and what they become.
_APPROXIMATED = {
    5: (1, "dative bonds imported as single"),
    6: (3, "quadruple bonds imported as triple"),
    7: (1, "partial bonds imported as single"),
}

LABELLED_STEREO = "stereocentres without a wedge imported as R/S labels"
UNREAD_STEREO = "stereocentres NOT read"
UNDEFINED_STEREO = (
    "stereocentres in a perspective drawing have no configuration in ReShiki"
)
CHANGED_HYDROGENS = "atoms got another number of hydrogens than drawn in ReShiki"

_context = None


class RskError(ValueError):
    """The file is not a ReShiki drawing this importer can read."""


def parse_rsk(document):
    """Turn a decoded .rsk document into atoms and bonds for the editor.

    Returns ``(atoms, bonds, notes)``. Atoms carry ``id, symbol, x, y, charge,
    radical, explicit_h, no_implicit, winding``; bonds carry ``a, b, order, stereo,
    projection`` where ``order`` may still be ``AROMATIC``. ``notes`` counts what
    was skipped or changed.
    """
    if not isinstance(document, dict) or not isinstance(document.get("atoms"), list):
        raise RskError("This is not a ReShiki drawing: it has no atom list.")
    version = document.get("version")
    if not isinstance(version, int):
        raise RskError("This is not a ReShiki drawing: it has no document version.")

    notes = Counter()
    if version > KNOWN_VERSION:
        notes[
            f"file is ReShiki format {version}; importer knows up to {KNOWN_VERSION}"
        ] += 1

    generic = document.get("generic") or {}
    alternatives = {site.get("atom") for site in generic.get("alternatives") or []}
    if generic.get("links"):
        notes["link-node repeat ranges dropped"] += len(generic["links"])
    if generic.get("repeats"):
        notes["repeat-unit brackets dropped"] += len(generic["repeats"])

    atoms = []
    kept = set()
    for raw in document["atoms"]:
        try:
            atom_id = int(raw["id"])
            symbol = str(raw["element"])
            x = float(raw["position"]["x"])
            y = float(raw["position"]["y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RskError(f"An atom in this drawing is incomplete: {exc}") from exc
        if atom_id in alternatives:
            notes["generic-structure sites skipped"] += 1
            continue
        if symbol in ("", "*") or raw.get("centroid"):
            notes["centroid and placeholder atoms skipped"] += 1
            continue
        if raw.get("isotope"):
            notes["isotope labels dropped"] += 1
        atoms.append(
            {
                "id": atom_id,
                "symbol": symbol,
                "x": x,
                "y": y,
                "charge": int(raw.get("charge", 0) or 0),
                "radical": int(raw.get("radical_electrons", 0) or 0),
                "explicit_h": int(raw.get("explicit_h", 0) or 0),
                "no_implicit": bool(raw.get("no_implicit")),
                "winding": read_winding(raw.get("stereo")),
            }
        )
        if atoms[-1]["radical"] >= 3:
            notes["atoms with more than 2 radical electrons imported unchanged"] += 1
        kept.add(atom_id)

    bonds = []
    for raw in document.get("bonds", []):
        try:
            a, b, order = int(raw["a"]), int(raw["b"]), int(raw["order"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RskError(f"A bond in this drawing is incomplete: {exc}") from exc
        if a not in kept or b not in kept or a == b:
            notes["bonds to skipped atoms dropped"] += 1
            continue
        if order == 0:
            notes["hydrogen-interaction bonds dropped"] += 1
            continue
        if raw.get("distance_derived"):
            # ReShiki itself treats these crystal bonds as unvalidated chemistry.
            notes["crystal distance-derived bonds imported unvalidated"] += 1
        if order == 4:
            order = AROMATIC
        elif order in _APPROXIMATED:
            order, note = _APPROXIMATED[order]
            notes[note] += 1
        elif order not in (1, 2, 3):
            notes["unknown bond orders imported as single"] += 1
            order = 1
        stereo = 0
        if order == 1 and not raw.get("projection"):
            display = raw.get("display", "plain")
            if display in _WEDGE_DISPLAYS:
                stereo = WEDGE
            elif display in _DASH_DISPLAYS:
                stereo = DASH
        bonds.append(
            {
                "a": a,
                "b": b,
                "order": order,
                "stereo": stereo,
                "projection": bool(raw.get("projection")),
            }
        )

    for key, label in (
        ("arrows", "arrows"),
        ("annotations", "text annotations"),
        ("graphics", "shapes"),
        ("reactions", "reaction schemes"),
        ("models", "3D models"),
    ):
        count = len(document.get(key) or [])
        if count:
            notes[f"{label} skipped"] += count
    return atoms, bonds, notes


def read_winding(stereo):
    """An atom's stored configuration as ``(clockwise, neighbour ids)``, or None.

    ReShiki keeps the configuration of Haworth and Fischer drawings here only;
    their bonds show the perspective and say nothing about stereo.
    """
    if not isinstance(stereo, dict) or stereo.get("winding") not in ("cw", "ccw"):
        return None
    neighbors = stereo.get("neighbors")
    if not isinstance(neighbors, list):
        return None
    return stereo["winding"] == "cw", tuple(neighbors)


def aromatic_systems(bonds):
    """Group the aromatic bonds into connected ring systems."""
    parent = {}

    def find(key):
        while parent.setdefault(key, key) != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    aromatic = [bond for bond in bonds if bond["order"] == AROMATIC]
    for bond in aromatic:
        parent[find(bond["a"])] = find(bond["b"])
    systems = {}
    for bond in aromatic:
        systems.setdefault(find(bond["a"]), []).append(bond)
    return list(systems.values())


def kekulize_system(Chem, atoms_by_id, bonds, system, radical_on=None):
    """Kekulize one aromatic ring system with RDKit; returns {bond index: order}."""
    members = {bond["a"] for bond in system} | {bond["b"] for bond in system}
    touching = [bond for bond in bonds if bond["a"] in members or bond["b"] in members]
    involved = (
        members | {bond["a"] for bond in touching} | {bond["b"] for bond in touching}
    )
    mol = Chem.RWMol()
    index = {}
    for key in involved:
        atom = atoms_by_id[key]
        rd_atom = Chem.Atom(atom["symbol"])
        rd_atom.SetFormalCharge(atom["charge"])
        radical = atom["radical"] + (1 if key == radical_on else 0)
        rd_atom.SetNumRadicalElectrons(radical)
        rd_atom.SetNumExplicitHs(atom["explicit_h"])
        if key in members:
            rd_atom.SetIsAromatic(True)
        index[key] = mol.AddAtom(rd_atom)
    for bond in touching:
        if bond["order"] == AROMATIC and bond["a"] in members:
            bond_type = Chem.BondType.AROMATIC
        else:
            bond_type = {
                1: Chem.BondType.SINGLE,
                2: Chem.BondType.DOUBLE,
                3: Chem.BondType.TRIPLE,
            }.get(bond["order"], Chem.BondType.SINGLE)
        mol.AddBond(index[bond["a"]], index[bond["b"]], bond_type)
        if bond_type == Chem.BondType.AROMATIC:
            mol.GetBondBetweenAtoms(index[bond["a"]], index[bond["b"]]).SetIsAromatic(
                True
            )
    mol.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(mol)
    Chem.Kekulize(mol, clearAromaticFlags=True)
    return {
        id(bond): 2
        if mol.GetBondBetweenAtoms(index[bond["a"]], index[bond["b"]]).GetBondType()
        == Chem.BondType.DOUBLE
        else 1
        for bond in system
    }


def kekulize(atoms, bonds, notes):
    """Give aromatic bonds single/double orders, in place, one ring system at a time.

    Uses RDKit, which MoleditPy ships. A ring system with an odd electron count,
    such as a neutral cyclopentadienyl, gets one radical electron, which is what
    its electron count implies. A system that still cannot be kekulized has its
    aromatic bonds made single, so the rest of the drawing keeps its rings.
    """
    systems = aromatic_systems(bonds)
    if not systems:
        return
    try:
        from rdkit import Chem
    except ImportError as exc:
        logging.warning("%s: RDKit unavailable to kekulize: %s", PLUGIN_NAME, exc)
        Chem = None
    atoms_by_id = {atom["id"]: atom for atom in atoms}
    for system in systems:
        orders = None
        radical_atom = None
        if Chem is not None:
            try:
                orders = kekulize_system(Chem, atoms_by_id, bonds, system)
            except Exception as exc:  # noqa: BLE001 - RDKit raises several types
                logging.info(
                    "%s: kekulizing a ring system failed: %s", PLUGIN_NAME, exc
                )
                members = sorted({b["a"] for b in system} | {b["b"] for b in system})
                for key in members:
                    if atoms_by_id[key]["charge"] or atoms_by_id[key]["radical"]:
                        continue
                    try:
                        orders = kekulize_system(
                            Chem, atoms_by_id, bonds, system, radical_on=key
                        )
                    except Exception as retry_exc:  # noqa: BLE001 - try the next atom
                        logging.info(
                            "%s: radical on atom %s did not kekulize: %s",
                            PLUGIN_NAME,
                            key,
                            retry_exc,
                        )
                        continue
                    radical_atom = key
                    break
        if orders is None:
            logging.warning(
                "%s: could not kekulize %d aromatic bonds", PLUGIN_NAME, len(system)
            )
            for bond in system:
                bond["order"] = 1
            notes["aromatic bonds that could not be kekulized imported as single"] += (
                len(system)
            )
            continue
        for bond in system:
            bond["order"] = orders[id(bond)]
        if radical_atom is not None:
            atoms_by_id[radical_atom]["radical"] += 1
            notes["odd-electron aromatic rings given a radical"] += 1


def _odd_permutation(current, given):
    """True when an odd number of swaps turns ``given`` into ``current``."""
    ranks = [given.index(key) for key in current]
    return bool(sum(a > b for i, a in enumerate(ranks) for b in ranks[i + 1 :]) % 2)


def _cip_codes(Chem, mol, tags):
    """``{atom index: CIP code or None}`` for the real stereocentres in ``tags``."""
    from rdkit.Chem import rdCIPLabeler

    probe = Chem.Mol(mol)
    for i, tag in tags.items():
        probe.GetAtomWithIdx(i).SetChiralTag(tag)
    Chem.AssignStereochemistry(probe, cleanIt=True, force=True)
    centres = [
        atom
        for atom in map(probe.GetAtomWithIdx, tags)
        if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
    ]
    for atom in centres:
        atom.ClearProp("_CIPCode")
    rdCIPLabeler.AssignCIPLabels(probe)
    return {
        atom.GetIdx(): atom.GetProp("_CIPCode") if atom.HasProp("_CIPCode") else None
        for atom in centres
    }


def label_configurations(Chem, atoms, bonds, wedged, notes):
    """Set ``rs`` on the atoms whose configuration no wedge shows.

    ReShiki counts the winding over the listed neighbours as RDKit does over an
    atom's bonds, so the tag only needs the parity between the two orders.
    """
    mol = Chem.RWMol()
    index = {}
    for atom in atoms:
        rd_atom = Chem.Atom(atom["symbol"])
        rd_atom.SetFormalCharge(atom["charge"])
        rd_atom.SetNumRadicalElectrons(atom["radical"])
        index[atom["id"]] = mol.AddAtom(rd_atom)
    types = {2: Chem.BondType.DOUBLE, 3: Chem.BondType.TRIPLE}
    for bond in bonds:
        order = types.get(bond["order"], Chem.BondType.SINGLE)
        mol.AddBond(index[bond["a"]], index[bond["b"]], order)
    # One odd valence elsewhere in the drawing must not cost the stereocentres.
    Chem.SanitizeMol(mol, catchErrors=True)
    mol.UpdatePropertyCache(strict=False)
    Chem.FastFindRings(mol)

    ids = {i: key for key, i in index.items()}
    tags = {}
    unread = 0
    for atom in atoms:
        if atom["winding"] is None:
            continue
        clockwise, given = atom["winding"]
        i = index[atom["id"]]
        current = [
            ids[bond.GetOtherAtomIdx(i)] for bond in mol.GetAtomWithIdx(i).GetBonds()
        ]
        if len(given) != len(current) or set(given) != set(current):
            # A neighbour was skipped, so the order means nothing any more.
            unread += atom["id"] not in wedged
            continue
        tags[i] = (
            Chem.ChiralType.CHI_TETRAHEDRAL_CW
            if clockwise != _odd_permutation(current, given)
            else Chem.ChiralType.CHI_TETRAHEDRAL_CCW
        )

    shown = {i: tag for i, tag in tags.items() if ids[i] in wedged}
    # An atom missing from the codes is no stereocentre, so nothing is lost.
    codes = _cip_codes(Chem, mol, tags) if len(shown) < len(tags) else {}
    for atom in atoms:
        i = index[atom["id"]]
        if i not in codes or i in shown:
            continue
        # MoleditPy reads each label with only the wedged centres known. Where
        # the letter depends on another labelled centre it could be read wrong.
        alone = _cip_codes(Chem, mol, {**shown, i: tags[i]}).get(i)
        if codes[i] in ("R", "S") and alone == codes[i]:
            atom["rs"] = codes[i]
            notes[LABELLED_STEREO] += 1
        else:
            unread += 1
    if unread:
        notes[UNREAD_STEREO] += unread

    # A perspective drawing looks as if it had a configuration even where
    # ReShiki stores none, such as a sugar drawn on a blank Haworth ring.
    drawn = set()
    for bond in bonds:
        if bond["projection"]:
            ends = {index[bond["a"]], index[bond["b"]]}
            drawn |= ends
            for ring in mol.GetRingInfo().AtomRings():
                if ends <= set(ring):
                    drawn |= set(ring)
    drawn -= {index[a["id"]] for a in atoms if a["winding"] or a["id"] in wedged}
    undefined = sum(
        info.type == Chem.StereoType.Atom_Tetrahedral and info.centeredOn in drawn
        for info in (Chem.FindPotentialStereo(mol) if drawn else ())
    )
    if undefined:
        notes[UNDEFINED_STEREO] += undefined


def read_configurations(atoms, bonds, notes):
    """Keep the stereocentres ReShiki stores on the atoms, in place."""
    wedged = {bond["a"] for bond in bonds if bond["stereo"]}
    waiting = [a for a in atoms if a["winding"] is not None and a["id"] not in wedged]
    if not waiting and not any(bond["projection"] for bond in bonds):
        return
    try:
        from rdkit import Chem

        label_configurations(Chem, atoms, bonds, wedged, notes)
    except Exception as exc:  # noqa: BLE001 - RDKit raises several types
        logging.warning("%s: reading stereocentres failed: %s", PLUGIN_NAME, exc)
        for atom in waiting:
            atom.pop("rs", None)
        notes.pop(LABELLED_STEREO, None)
        if waiting:
            notes[UNREAD_STEREO] = len(waiting)


def hydrogen_counts(Chem, atoms, bonds, as_drawn):
    """Hydrogens RDKit gives each atom, with or without ReShiki's own counts."""
    mol = Chem.RWMol()
    index = {}
    for atom in atoms:
        try:
            rd_atom = Chem.Atom(atom["symbol"])
        except RuntimeError:  # not an element, such as a generic label
            rd_atom = Chem.Atom(0)
        rd_atom.SetFormalCharge(atom["charge"])
        rd_atom.SetNumRadicalElectrons(atom["radical"])
        if as_drawn:
            rd_atom.SetNumExplicitHs(atom["explicit_h"])
            rd_atom.SetNoImplicit(atom["no_implicit"])
        index[atom["id"]] = mol.AddAtom(rd_atom)
    types = {2: Chem.BondType.DOUBLE, 3: Chem.BondType.TRIPLE}
    for bond in bonds:
        order = types.get(bond["order"], Chem.BondType.SINGLE)
        mol.AddBond(index[bond["a"]], index[bond["b"]], order)
    mol.UpdatePropertyCache(strict=False)
    return [atom.GetTotalNumHs() for atom in mol.GetAtoms()]


def check_hydrogens(atoms, bonds, notes):
    """Count the atoms whose hydrogens the editor, which has no field for them, changes."""
    if not any(atom["explicit_h"] or atom["no_implicit"] for atom in atoms):
        return
    try:
        from rdkit import Chem

        drawn = hydrogen_counts(Chem, atoms, bonds, True)
        default = hydrogen_counts(Chem, atoms, bonds, False)
    except Exception as exc:  # noqa: BLE001 - RDKit raises several types
        logging.warning("%s: comparing hydrogens failed: %s", PLUGIN_NAME, exc)
        return
    changed = sum(a != b for a, b in zip(drawn, default))
    if changed:
        notes[CHANGED_HYDROGENS] += changed


def layout(atoms, bonds):
    """Scene positions for the atoms: MoleditPy bond length, centred on the origin."""
    if not atoms:
        return {}
    position = {atom["id"]: (atom["x"], atom["y"]) for atom in atoms}
    lengths = sorted(
        math.dist(position[bond["a"]], position[bond["b"]])
        for bond in bonds
        if math.dist(position[bond["a"]], position[bond["b"]]) > 1e-6
    )
    typical = lengths[len(lengths) // 2] if lengths else RESHIKI_BOND_LENGTH
    scale = BOND_LENGTH / typical
    cx = sum(x for x, _ in position.values()) / len(position)
    cy = sum(y for _, y in position.values()) / len(position)
    # Both programs draw with y pointing down, so no flip is needed.
    return {
        key: ((x - cx) * scale, (y - cy) * scale) for key, (x, y) in position.items()
    }


def read_rsk(path):
    """Read and convert a .rsk file. Returns ``(atoms, bonds, positions, notes)``."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RskError(f"Could not read {os.path.basename(path)}: {exc}") from exc
    return convert(document)


def convert(document):
    """Convert a decoded document. Returns ``(atoms, bonds, positions, notes)``."""
    atoms, bonds, notes = parse_rsk(document)
    if not atoms:
        raise RskError("This ReShiki drawing contains no atoms to import.")
    kekulize(atoms, bonds, notes)
    read_configurations(atoms, bonds, notes)
    check_hydrogens(atoms, bonds, notes)
    return atoms, bonds, layout(atoms, bonds), notes


def summary(atoms, bonds, notes, verb="Imported"):
    text = f"{verb} {len(atoms)} atoms and {len(bonds)} bonds from ReShiki."
    if notes:
        text += (
            " "
            + "; ".join(f"{count} {label}" for label, count in sorted(notes.items()))
            + "."
        )
    return text


def macos_pasteboard_data(kind=NATIVE_TYPE):
    """Bytes of ``kind`` on the macOS general pasteboard, or None.

    Qt only lists pasteboard types it has a converter for, so ReShiki's own
    type never reaches ``QMimeData`` on macOS; read it from AppKit instead.
    Every call has its exact prototype: ``objc_msgSend`` with a wrong one
    crashes the process rather than raising.
    """
    import ctypes

    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    except OSError:
        return None
    ptr = ctypes.c_void_p
    objc.objc_getClass.restype = ptr
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ptr
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.objc_autoreleasePoolPush.restype = ptr
    objc.objc_autoreleasePoolPush.argtypes = []
    objc.objc_autoreleasePoolPop.restype = None
    objc.objc_autoreleasePoolPop.argtypes = [ptr]
    address = ctypes.cast(objc.objc_msgSend, ptr).value
    send = ctypes.CFUNCTYPE(ptr, ptr, ptr)(address)
    send_object = ctypes.CFUNCTYPE(ptr, ptr, ptr, ptr)(address)
    send_string = ctypes.CFUNCTYPE(ptr, ptr, ptr, ctypes.c_char_p)(address)
    send_length = ctypes.CFUNCTYPE(ctypes.c_ulong, ptr, ptr)(address)

    def sel(name):
        return objc.sel_registerName(name.encode())

    pool = objc.objc_autoreleasePoolPush()
    try:
        pasteboard_class = objc.objc_getClass(b"NSPasteboard")
        string_class = objc.objc_getClass(b"NSString")
        if not pasteboard_class or not string_class:
            return None
        pasteboard = send(pasteboard_class, sel("generalPasteboard"))
        name = send_string(string_class, sel("stringWithUTF8String:"), kind.encode())
        if not pasteboard or not name:
            return None
        data = send_object(pasteboard, sel("dataForType:"), name)
        if not data:
            return None
        length = send_length(data, sel("length"))
        if length > CLIPBOARD_LIMIT:
            raise RskError(
                "The ReShiki drawing on the clipboard is too large to paste."
            )
        start = send(data, sel("bytes"))
        # Copy out before the pool releases the NSData.
        return ctypes.string_at(start, length) if start and length else None
    finally:
        objc.objc_autoreleasePoolPop(pool)


def clipboard_document(mime, native=None):
    """The ReShiki document on the clipboard, decoded, or None when there is none.

    ``native`` is ReShiki's own format read outside Qt (macOS), used when Qt
    does not offer it.
    """
    if mime is None and native is None:
        return None
    raw = native
    for fmt in _CLIPBOARD_FORMATS if mime is not None else ():
        if mime.hasFormat(fmt):
            raw = bytes(mime.data(fmt))
            break
    if raw is not None:
        # Windows rounds clipboard memory up, so the JSON can trail NULs.
        text = raw.decode("utf-8", errors="replace").rstrip("\x00")
    else:
        text = mime.text() if mime.hasText() else ""
        for prefix in _TEXT_PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix) :]
                break
        else:
            return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RskError(
            f"The ReShiki drawing on the clipboard could not be read: {exc}"
        ) from exc


def load_into_editor(context, atoms, bonds, positions, replace=True):
    from PySide6.QtCore import QPointF

    scene = context.scene
    if replace:
        context.clear_canvas(push_to_undo=True)
    cx, cy = view_center(context)
    items = {}
    for atom in atoms:
        x, y = positions[atom["id"]]
        atom_id = scene.create_atom(
            atom["symbol"],
            QPointF(x + cx, y + cy),
            charge=atom["charge"],
            radical=atom["radical"],
        )
        items[atom["id"]] = scene.atom_items[atom_id]
        if atom.get("rs"):
            scene.set_atom_rs_label(items[atom["id"]], atom["rs"])
    for bond in bonds:
        scene.create_bond(
            items[bond["a"]],
            items[bond["b"]],
            bond_order=bond["order"],
            bond_stereo=bond["stereo"],
        )
    context.refresh_2d_scene()
    context.push_undo_checkpoint()


def report(atoms, bonds, notes, verb="Imported"):
    """Say what was imported; a lost configuration gets a dialog of its own."""
    _context.show_status_message(summary(atoms, bonds, notes, verb), 8000)
    if notes[UNREAD_STEREO]:
        _warn(
            f"The configuration of {notes[UNREAD_STEREO]} stereocentre(s) in this "
            "drawing could not be read. Set them with wedges or R/S labels before "
            "converting to 3D."
        )


def view_center(context):
    """Scene point at the middle of the 2D view, where the host places opened files."""
    try:
        view = context.get_main_window().init_manager.view_2d
        center = view.mapToScene(view.viewport().rect().center())
        return center.x(), center.y()
    except AttributeError:
        return 0.0, 0.0


def _warn(message):
    try:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.warning(_context.get_main_window(), PLUGIN_NAME, message)
    except Exception:  # noqa: BLE001 - fall back to the status bar when no dialog can open
        _context.show_status_message(message, 8000)


def open_rsk(path):
    """File opener: replace the 2D drawing with the ReShiki drawing at ``path``."""
    try:
        atoms, bonds, positions, notes = read_rsk(path)
    except RskError as exc:
        _warn(str(exc))
        raise
    load_into_editor(_context, atoms, bonds, positions)
    report(atoms, bonds, notes)


def paste_from_clipboard():
    """Add the drawing ReShiki last copied to the 2D editor, at the view centre."""
    from PySide6.QtWidgets import QApplication

    try:
        native = macos_pasteboard_data() if sys.platform == "darwin" else None
        document = clipboard_document(QApplication.clipboard().mimeData(), native)
        if document is None:
            _context.show_status_message(
                "The clipboard holds no ReShiki drawing. Copy one in ReShiki first.",
                5000,
            )
            return
        atoms, bonds, positions, notes = convert(document)
    except RskError as exc:
        _warn(str(exc))
        return
    load_into_editor(_context, atoms, bonds, positions, replace=False)
    report(atoms, bonds, notes, "Pasted")


def _handle_drop(path):
    if not str(path).lower().endswith(EXTENSION):
        return False
    try:
        open_rsk(path)
    except RskError:
        pass
    return True


def initialize(context):
    global _context
    _context = context
    context.register_file_opener(EXTENSION, open_rsk)
    context.register_drop_handler(_handle_drop)
    context.add_menu_action(
        "Edit/Paste from ReShiki", paste_from_clipboard, shortcut=PASTE_SHORTCUT
    )
