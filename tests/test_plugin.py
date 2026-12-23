import importlib.util
import json
import math
import os
import re
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "reshiki_importer.py"
RESHIKI = ROOT.parent / "ReShiki"
HOST_SOURCE = ROOT.parent / "python_molecular_editor" / "moleditpy" / "src"


@pytest.fixture
def plugin():
    spec = importlib.util.spec_from_file_location("reshiki_importer", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeContext:
    def __init__(self):
        self.openers = {}
        self.drop_handlers = []
        self.menu_actions = {}
        self.messages = []
        self.calls = []
        self.scene = FakeScene()

    def register_file_opener(self, extension, callback, priority=0):
        self.openers[extension] = callback

    def register_drop_handler(self, callback, priority=0):
        self.drop_handlers.append(callback)

    def add_menu_action(self, path, callback, text=None, icon=None, shortcut=None):
        self.menu_actions[path] = (callback, shortcut)

    def show_status_message(self, message, timeout=3000):
        self.messages.append(message)

    def get_main_window(self):
        return None

    def clear_canvas(self, push_to_undo=True):
        self.calls.append("clear")
        self.scene.atoms.clear()
        self.scene.bonds.clear()

    def refresh_2d_scene(self):
        self.calls.append("refresh")

    def fit_2d_view(self):
        self.calls.append("fit")

    def push_undo_checkpoint(self):
        self.calls.append("undo")


class FakeScene:
    def __init__(self):
        self.atoms = []
        self.bonds = []
        self.atom_items = {}
        self.labels = {}

    def set_atom_rs_label(self, atom_item, label):
        self.labels[atom_item] = label

    def create_atom(self, symbol, pos, charge=0, radical=0):
        atom_id = len(self.atoms)
        self.atoms.append((symbol, pos.x(), pos.y(), charge, radical))
        self.atom_items[atom_id] = atom_id
        return atom_id

    def create_bond(self, start, end, bond_order=None, bond_stereo=None):
        self.bonds.append((start, end, bond_order, bond_stereo))


class FakeMime:
    def __init__(self, formats=None, text=None):
        self.formats = formats or {}
        self._text = text

    def hasFormat(self, fmt):
        return fmt in self.formats

    def data(self, fmt):
        return self.formats[fmt]

    def hasText(self):
        return self._text is not None

    def text(self):
        return self._text


class FakePoint:
    def __init__(self, x, y):
        self._x, self._y = x, y

    def x(self):
        return self._x

    def y(self):
        return self._y


@pytest.fixture
def qt_stub(monkeypatch):
    """QPointF without a GUI toolkit, so placement runs headless."""
    core = types.ModuleType("PySide6.QtCore")
    core.QPointF = FakePoint
    widgets = types.ModuleType("PySide6.QtWidgets")
    widgets.QMessageBox = None
    package = types.ModuleType("PySide6")
    package.QtCore, package.QtWidgets = core, widgets
    clipboard = types.SimpleNamespace(mime=None)
    clipboard.mimeData = lambda: clipboard.mime
    widgets.QApplication = types.SimpleNamespace(clipboard=lambda: clipboard)
    monkeypatch.setitem(sys.modules, "PySide6", package)
    monkeypatch.setitem(sys.modules, "PySide6.QtCore", core)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", widgets)
    return clipboard


def atom(atom_id, element="C", x=0.0, y=0.0, **extra):
    return {"id": atom_id, "element": element, "position": {"x": x, "y": y}, **extra}


def bond(a, b, order=1, display="plain", **extra):
    return {"a": a, "b": b, "order": order, "display": display, **extra}


def drawing(atoms, bonds=(), **extra):
    return {"version": 15, "atoms": list(atoms), "bonds": list(bonds), **extra}


def benzene(order=4):
    atoms = [
        atom(
            i + 1,
            x=42 * math.cos(math.radians(60 * i)),
            y=42 * math.sin(math.radians(60 * i)),
        )
        for i in range(6)
    ]
    return drawing(atoms, [bond(i + 1, (i + 1) % 6 + 1, order) for i in range(6)])


def test_metadata_matches_the_registry_contract(plugin):
    for name in (
        "PLUGIN_NAME",
        "PLUGIN_VERSION",
        "PLUGIN_AUTHOR",
        "PLUGIN_DESCRIPTION",
    ):
        assert getattr(plugin, name).strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:a\d+)?", plugin.PLUGIN_VERSION)
    assert not hasattr(plugin, "run") and not hasattr(plugin, "autorun")


def test_importing_needs_no_qt_or_rdkit():
    source = PLUGIN.read_text(encoding="utf-8")
    top_level = [
        line for line in source.splitlines() if line.startswith(("import ", "from "))
    ]
    assert not any("PySide6" in line or "rdkit" in line for line in top_level)


def test_initialize_registers_the_opener_drop_handler_and_paste(plugin):
    context = FakeContext()
    plugin.initialize(context)
    assert set(context.openers) == {".rsk"}
    assert len(context.drop_handlers) == 1
    assert context.menu_actions == {
        "Edit/Paste from ReShiki": (plugin.paste_from_clipboard, "Ctrl+Alt+V")
    }


def test_atoms_charges_and_radicals(plugin):
    atoms, bonds, notes = plugin.parse_rsk(
        drawing(
            [
                atom(1, "N", charge=1),
                atom(2, "C", 42, radical_electrons=1),
                atom(3, "O", 84),
            ],
            [bond(1, 2), bond(2, 3, 2)],
        )
    )
    assert [(a["symbol"], a["charge"], a["radical"]) for a in atoms] == [
        ("N", 1, 0),
        ("C", 0, 1),
        ("O", 0, 0),
    ]
    assert [(b["a"], b["b"], b["order"]) for b in bonds] == [(1, 2, 1), (2, 3, 2)]
    assert not notes


def test_radical_electrons_above_two_are_noted(plugin):
    atoms, _, notes = plugin.parse_rsk(drawing([atom(1, "C", radical_electrons=3)]))
    assert atoms[0]["radical"] == 3
    assert notes == {"atoms with more than 2 radical electrons imported unchanged": 1}


@pytest.mark.parametrize(
    "display, stereo",
    [
        ("wedge", 1),
        ("hollow_wedge", 1),
        ("bold", 1),
        ("hash", 2),
        ("hashed", 2),
        ("wavy", 0),
        ("plain", 0),
    ],
)
def test_single_bond_displays_become_stereo(plugin, display, stereo):
    _, bonds, _ = plugin.parse_rsk(
        drawing([atom(1), atom(2, x=42)], [bond(1, 2, 1, display)])
    )
    assert bonds[0]["stereo"] == stereo


def test_bold_aromatic_edges_and_projections_carry_no_stereo(plugin):
    _, bonds, _ = plugin.parse_rsk(
        drawing(
            [atom(1), atom(2, x=42), atom(3, x=84)],
            [bond(1, 2, 4, "bold"), bond(2, 3, 1, "wedge", projection=True)],
        )
    )
    assert [b["stereo"] for b in bonds] == [0, 0]


def test_unusual_orders_are_approximated_and_reported(plugin):
    atoms = [atom(i, x=42 * i) for i in range(1, 7)]
    bonds = [bond(1, 2, 5), bond(2, 3, 6), bond(3, 4, 7), bond(4, 5, 0), bond(5, 6, 9)]
    _, parsed, notes = plugin.parse_rsk(drawing(atoms, bonds))
    assert [b["order"] for b in parsed] == [1, 3, 1, 1]
    assert notes["dative bonds imported as single"] == 1
    assert notes["quadruple bonds imported as triple"] == 1
    assert notes["hydrogen-interaction bonds dropped"] == 1
    assert notes["unknown bond orders imported as single"] == 1


def test_solid_dative_bond_imports_as_plain_single(plugin):
    _, parsed, notes = plugin.parse_rsk(
        drawing(
            [atom(1, "P"), atom(2, "Lu", x=42)], [bond(1, 2, 5, "solid")], version=62
        )
    )
    assert [(b["order"], b["stereo"]) for b in parsed] == [(1, 0)]
    assert notes == {"dative bonds imported as single": 1}


def test_centroids_and_their_bonds_are_skipped(plugin):
    atoms, bonds, notes = plugin.parse_rsk(
        drawing(
            [atom(1, "Fe"), atom(2, "*", centroid=[3]), atom(3, x=42)],
            [bond(1, 2), bond(2, 3)],
        )
    )
    assert [a["id"] for a in atoms] == [1, 3]
    assert bonds == []
    assert notes["centroid and placeholder atoms skipped"] == 1
    assert notes["bonds to skipped atoms dropped"] == 2


def test_generic_structure_sites_are_skipped_and_reported(plugin):
    atoms, bonds, notes = plugin.parse_rsk(
        drawing(
            [atom(1, "*"), atom(2, x=42), atom(3, "C", 84)],
            [bond(1, 2), bond(2, 3)],
            generic={
                "alternatives": [
                    {"atom": 1, "choices": [{"kind": "element", "symbol": "Cl"}]}
                ],
                "links": [{"atom": 3, "min": 1, "max": 3}],
                "repeats": [{"members": [2], "crossings": []}],
            },
        )
    )
    assert [a["id"] for a in atoms] == [2, 3]
    assert len(bonds) == 1
    assert notes["generic-structure sites skipped"] == 1
    assert notes["link-node repeat ranges dropped"] == 1
    assert notes["repeat-unit brackets dropped"] == 1


def test_crystal_distance_bonds_are_kept_and_reported(plugin):
    _, bonds, notes = plugin.parse_rsk(
        drawing(
            [atom(1, "Na"), atom(2, "Cl", 42), atom(3, "Na", 84)],
            [bond(1, 2, distance_derived=True), bond(2, 3, distance_derived=True)],
            version=30,
        )
    )
    assert len(bonds) == 2
    assert notes == {"crystal distance-derived bonds imported unvalidated": 2}


def test_3d_models_are_reported(plugin):
    _, _, notes = plugin.parse_rsk(drawing([atom(1)], models=[{}]))
    assert notes == {"3D models skipped": 1}


@pytest.mark.parametrize("version", list(range(30, 63)))
def test_current_formats_load_without_a_version_note(plugin, version):
    _, _, notes = plugin.parse_rsk(drawing([atom(1)], version=version))
    assert not notes


def test_figure_content_is_reported(plugin):
    _, _, notes = plugin.parse_rsk(
        drawing(
            [atom(1)], arrows=[{}, {}], annotations=[{}], graphics=[], reactions=[{}]
        )
    )
    assert notes == {
        "arrows skipped": 2,
        "text annotations skipped": 1,
        "reaction schemes skipped": 1,
    }


def test_abbreviation_members_are_imported_expanded(plugin):
    atoms, bonds, _ = plugin.parse_rsk(
        drawing(
            [atom(1), atom(2, "O", 42), atom(3, x=84)],
            [bond(1, 2), bond(2, 3)],
            abbreviations=[{"label": "OMe", "anchor": 2, "members": [2, 3]}],
        )
    )
    assert len(atoms) == 3 and len(bonds) == 2


def test_newer_versions_load_with_a_note(plugin):
    atoms, _, notes = plugin.parse_rsk({"version": 99, "atoms": [atom(1)]})
    assert len(atoms) == 1
    assert any("format 99" in label for label in notes)


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"atoms": []},
        {"version": 15},
        {"version": "15", "atoms": []},
        {"version": 15, "atoms": [{"id": 1}]},
    ],
)
def test_malformed_documents_are_rejected(plugin, document):
    with pytest.raises(plugin.RskError):
        plugin.parse_rsk(document)


def test_layout_uses_the_editor_bond_length_and_centres(plugin):
    atoms, bonds, _ = plugin.parse_rsk(
        drawing([atom(1, x=100, y=50), atom(2, x=142, y=50)], [bond(1, 2)])
    )
    positions = plugin.layout(atoms, bonds)
    assert positions[1] == pytest.approx((-37.5, 0.0))
    assert positions[2] == pytest.approx((37.5, 0.0))


def test_layout_without_bonds_uses_reshiki_default_length(plugin):
    atoms, bonds, _ = plugin.parse_rsk(drawing([atom(1), atom(2, x=42)]))
    positions = plugin.layout(atoms, bonds)
    assert math.dist(positions[1], positions[2]) == pytest.approx(75.0)


def test_kekulize_benzene(plugin):
    pytest.importorskip("rdkit")
    atoms, bonds, notes = plugin.parse_rsk(benzene())
    plugin.kekulize(atoms, bonds, notes)
    assert sorted(b["order"] for b in bonds) == [1, 1, 1, 2, 2, 2]
    assert not notes


def test_kekulize_pyrrole_nh(plugin):
    pytest.importorskip("rdkit")
    atoms = [atom(1, "N", explicit_h=1)] + [atom(i, x=42 * i) for i in range(2, 6)]
    bonds = [bond(i, i % 5 + 1, 4) for i in range(1, 6)]
    atoms, bonds, notes = plugin.parse_rsk(drawing(atoms, bonds))
    plugin.kekulize(atoms, bonds, notes)
    assert sorted(b["order"] for b in bonds) == [1, 1, 1, 2, 2]
    assert not notes


def cyclopentadienyl(first_id=1, x0=0.0):
    atoms = [
        atom(
            first_id + i,
            x=x0 + 42 * math.cos(math.radians(72 * i)),
            y=42 * math.sin(math.radians(72 * i)),
            explicit_h=1,
            no_implicit=True,
        )
        for i in range(5)
    ]
    bonds = [bond(first_id + i, first_id + (i + 1) % 5, 4) for i in range(5)]
    return atoms, bonds


def test_neutral_cyclopentadienyl_gets_one_radical(plugin):
    pytest.importorskip("rdkit")
    cp_atoms, cp_bonds = cyclopentadienyl()
    atoms, bonds, notes = plugin.parse_rsk(drawing(cp_atoms, cp_bonds))
    plugin.kekulize(atoms, bonds, notes)
    assert sorted(b["order"] for b in bonds) == [1, 1, 1, 2, 2]
    assert sum(a["radical"] for a in atoms) == 1
    assert notes == {"odd-electron aromatic rings given a radical": 1}


def test_one_bad_ring_system_leaves_the_others_aromatic(plugin):
    pytest.importorskip("rdkit")
    ring = benzene()
    # An aromatic bond between two charged nitrogens cannot be kekulized at all.
    bad = [atom(11, "N", x=500, charge=1), atom(12, "N", x=542, charge=1)]
    atoms, bonds, notes = plugin.parse_rsk(
        drawing(ring["atoms"] + bad, ring["bonds"] + [bond(11, 12, 4)])
    )
    plugin.kekulize(atoms, bonds, notes)
    assert sorted(b["order"] for b in bonds[:6]) == [1, 1, 1, 2, 2, 2]
    assert bonds[6]["order"] == 1
    assert notes == {"aromatic bonds that could not be kekulized imported as single": 1}


def test_unkekulizable_rings_fall_back_to_single(plugin, monkeypatch):
    atoms, bonds, notes = plugin.parse_rsk(benzene())
    monkeypatch.setitem(sys.modules, "rdkit", None)
    plugin.kekulize(atoms, bonds, notes)
    assert all(b["order"] == 1 for b in bonds)
    assert notes["aromatic bonds that could not be kekulized imported as single"] == 6


def test_open_replaces_the_drawing(plugin, qt_stub, tmp_path):
    path = tmp_path / "ethanol.rsk"
    path.write_text(
        json.dumps(
            drawing(
                [atom(1), atom(2, x=42), atom(3, "O", 84)],
                [bond(1, 2, 1, "wedge"), bond(2, 3)],
                arrows=[{}],
            )
        ),
        encoding="utf-8",
    )
    context = FakeContext()
    plugin.initialize(context)
    context.openers[".rsk"](str(path))
    assert [a[0] for a in context.scene.atoms] == ["C", "C", "O"]
    assert context.scene.bonds == [(0, 1, 1, 1), (1, 2, 1, 0)]
    assert context.calls == ["clear", "refresh", "undo"]
    assert "Imported 3 atoms and 2 bonds" in context.messages[-1]
    assert "1 arrows skipped" in context.messages[-1]


def test_open_centres_the_molecule_in_the_current_view(plugin, qt_stub, tmp_path):
    class View:
        def viewport(self):
            return self

        def rect(self):
            return self

        def center(self):
            return "viewport centre"

        def mapToScene(self, point):
            assert point == "viewport centre"
            return FakePoint(500.0, -200.0)

    window = types.SimpleNamespace(init_manager=types.SimpleNamespace(view_2d=View()))
    path = tmp_path / "ethane.rsk"
    path.write_text(
        json.dumps(drawing([atom(1), atom(2, x=42)], [bond(1, 2)])), encoding="utf-8"
    )
    context = FakeContext()
    context.get_main_window = lambda: window
    plugin.initialize(context)
    context.openers[".rsk"](str(path))
    placed = [(x, y) for _, x, y, _, _ in context.scene.atoms]
    assert placed == [pytest.approx((462.5, -200.0)), pytest.approx((537.5, -200.0))]


def test_open_rejects_a_broken_file_without_touching_the_drawing(
    plugin, qt_stub, tmp_path
):
    path = tmp_path / "broken.rsk"
    path.write_text("{not json", encoding="utf-8")
    context = FakeContext()
    plugin.initialize(context)
    with pytest.raises(plugin.RskError):
        context.openers[".rsk"](str(path))
    assert context.calls == []
    assert "broken.rsk" in context.messages[-1]


def test_drop_handler_claims_only_rsk_files(plugin, qt_stub, tmp_path):
    context = FakeContext()
    plugin.initialize(context)
    drop = context.drop_handlers[0]
    assert drop(str(tmp_path / "molecule.mol")) is False
    broken = tmp_path / "Broken.RSK"
    broken.write_text("[]", encoding="utf-8")
    assert drop(str(broken)) is True
    assert context.calls == []


@pytest.mark.skipif(
    not RESHIKI.is_dir(), reason="ReShiki checkout not found beside this repository"
)
def test_every_drawing_in_the_reshiki_repository_imports():
    """Parity check against real files, when ReShiki is checked out next to this repo."""
    spec = importlib.util.spec_from_file_location("reshiki_importer", PLUGIN)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    files = [
        p
        for p in RESHIKI.rglob("*.rsk")
        if not {"target", "node_modules", ".git"} & set(p.parts)
    ]
    assert files
    imported = 0
    for path in files:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not plugin.parse_rsk(document)[0]:
            with pytest.raises(plugin.RskError):
                plugin.read_rsk(str(path))
            continue
        atoms, bonds, positions, notes = plugin.read_rsk(str(path))
        imported += 1
        assert len(positions) == len(atoms), path
        assert all(b["order"] in (1, 2, 3) for b in bonds), path
        if "rdkit" in sys.modules:
            assert not any("kekulized" in label for label in notes), (path, notes)
    assert imported


ETHANOL = drawing([atom(1), atom(2, x=42), atom(3, "O", 84)], [bond(1, 2), bond(2, 3)])


@pytest.mark.parametrize(
    "fmt",
    [
        'application/x-qt-windows-mime;value="dev.reshiki.drawing"',
        "dev.reshiki.drawing",
        "application/x-reshiki-drawing+json",
    ],
)
def test_clipboard_reads_reshikis_native_format(plugin, fmt):
    # Windows hands back the whole rounded-up allocation, NULs included.
    raw = json.dumps(ETHANOL).encode("utf-8") + b"\x00\x00\x00"
    mime = FakeMime({fmt: raw}, text="CCO")
    assert plugin.clipboard_document(mime) == ETHANOL


@pytest.mark.parametrize("prefix", ["RESHIKI_DRAWING_V1\n", "MORUNO_DRAWING_V1\n"])
def test_clipboard_reads_reshikis_text_copy(plugin, prefix):
    mime = FakeMime(text=prefix + json.dumps(ETHANOL))
    assert plugin.clipboard_document(mime) == ETHANOL


@pytest.mark.parametrize(
    "mime", [None, FakeMime(), FakeMime(text="CCO"), FakeMime(text='{"version": 15}')]
)
def test_clipboard_without_a_reshiki_drawing(plugin, mime):
    assert plugin.clipboard_document(mime) is None


def test_clipboard_with_a_broken_drawing_is_an_error(plugin):
    with pytest.raises(plugin.RskError):
        plugin.clipboard_document(FakeMime(text="RESHIKI_DRAWING_V1\n{not json"))


def test_paste_adds_to_the_drawing(plugin, qt_stub):
    qt_stub.mime = FakeMime({"dev.reshiki.drawing": json.dumps(ETHANOL).encode()})
    context = FakeContext()
    context.scene.atoms.append(("N", 0.0, 0.0, 0, 0))
    plugin.initialize(context)
    context.menu_actions["Edit/Paste from ReShiki"][0]()
    assert [a[0] for a in context.scene.atoms] == ["N", "C", "C", "O"]
    assert context.calls == ["refresh", "undo"]
    assert context.messages[-1].startswith("Pasted 3 atoms and 2 bonds from ReShiki.")


def test_paste_with_nothing_to_paste_leaves_the_drawing(plugin, qt_stub):
    qt_stub.mime = FakeMime(text="CCO")
    context = FakeContext()
    plugin.initialize(context)
    plugin.paste_from_clipboard()
    assert context.calls == [] and context.scene.atoms == []
    assert "no ReShiki drawing" in context.messages[-1]


@pytest.mark.parametrize("text", ["{not json", json.dumps(drawing([]))])
def test_paste_of_an_unusable_drawing_warns(plugin, qt_stub, text):
    qt_stub.mime = FakeMime(text="RESHIKI_DRAWING_V1\n" + text)
    context = FakeContext()
    plugin.initialize(context)
    plugin.paste_from_clipboard()
    assert context.calls == []
    assert "ReShiki" in context.messages[-1]


def test_clipboard_reads_native_bytes_read_outside_qt(plugin):
    raw = json.dumps(ETHANOL).encode("utf-8")
    assert plugin.clipboard_document(None, raw) == ETHANOL
    assert plugin.clipboard_document(FakeMime(text="CCO"), raw) == ETHANOL


def test_paste_reads_the_macos_pasteboard_only_on_macos(plugin, qt_stub, monkeypatch):
    reads = []

    def fake_read():
        reads.append(True)
        return json.dumps(ETHANOL).encode("utf-8")

    monkeypatch.setattr(plugin, "macos_pasteboard_data", fake_read)
    qt_stub.mime = FakeMime()
    context = FakeContext()
    plugin.initialize(context)

    monkeypatch.setattr(sys, "platform", "win32")
    plugin.paste_from_clipboard()
    assert reads == [] and context.scene.atoms == []

    monkeypatch.setattr(sys, "platform", "darwin")
    plugin.paste_from_clipboard()
    assert reads == [True]
    assert [a[0] for a in context.scene.atoms] == ["C", "C", "O"]


@pytest.mark.skipif(sys.platform == "darwin", reason="AppKit is present on macOS")
def test_macos_reader_is_inert_elsewhere(plugin):
    assert plugin.macos_pasteboard_data() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS pasteboard")
def test_macos_reader_reads_reshikis_pasteboard_type(plugin, tmp_path):
    """Write the type the way ReShiki does (AppKit, from Swift) and read it back."""
    import shutil
    import subprocess

    if not shutil.which("swift"):
        pytest.skip("swift is not installed")
    payload = tmp_path / "ethanol.json"
    payload.write_bytes(json.dumps(ETHANOL).encode("utf-8"))
    writer = tmp_path / "write.swift"
    writer.write_text(
        "import AppKit\n"
        "let data = try! Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1]))\n"
        "let board = NSPasteboard.general\n"
        "board.clearContents()\n"
        'precondition(board.setData(data, forType: NSPasteboard.PasteboardType("dev.reshiki.drawing")))\n',
        encoding="utf-8",
    )
    subprocess.run(["swift", str(writer), str(payload)], check=True, timeout=300)
    assert plugin.macos_pasteboard_data() == payload.read_bytes()
    assert plugin.macos_pasteboard_data("dev.reshiki.not-there") is None
    assert plugin.clipboard_document(None, plugin.macos_pasteboard_data()) == ETHANOL


# --- configurations stored on the atoms (Haworth and Fischer drawings) -------

GLUCOSE = {1: "S", 2: "R", 3: "S", 4: "S", 5: "R"}  # alpha-D-glucopyranose
HAWORTH_WINDINGS = {
    1: ("cw", [6, 2, 7]),
    2: ("cw", [1, 3, 8]),
    3: ("ccw", [2, 4, 9]),
    4: ("cw", [3, 5, 10]),
    5: ("ccw", [4, 6, 11]),
}


def haworth_glucose():
    """alpha-D-glucopyranose as ReShiki's Carbohydrates template stores it."""
    ring = [(75.6, 0), (37.8, 37.8), (-37.8, 37.8), (-75.6, 0), (-37.8, -37.8)]
    atoms = [atom(i, "C", x, y) for i, (x, y) in enumerate(ring, start=1)]
    atoms += [
        atom(6, "O", 37.8, -37.8),
        atom(7, "O", 75.6, 42),
        atom(8, "O", 37.8, 79.8),
        atom(9, "O", -37.8, -4.2),
        atom(10, "O", -75.6, 42),
        atom(11, "C", -37.8, -79.8),
        atom(12, "O", -1.4, -100.8),
    ]
    for key, (winding, neighbors) in HAWORTH_WINDINGS.items():
        atoms[key - 1]["stereo"] = {"winding": winding, "neighbors": list(neighbors)}
    bonds = [
        bond(1, 2, 1, "wedge", projection=True),
        bond(2, 3, 1, "bold", projection=True),
        bond(4, 3, 1, "wedge", projection=True),
    ]
    bonds += [bond(4, 5), bond(5, 6), bond(6, 1)]
    bonds += [bond(1, 7), bond(2, 8), bond(3, 9), bond(4, 10), bond(5, 11)]
    bonds += [bond(11, 12)]
    return drawing(atoms, bonds)


def labels_of(atoms):
    return {a["id"]: a["rs"] for a in atoms if "rs" in a}


def test_haworth_sugar_keeps_its_stereocentres(plugin):
    """Regression: every stereocentre of a Haworth sugar was lost without a note."""
    pytest.importorskip("rdkit")
    atoms, bonds, _, notes = plugin.convert(haworth_glucose())
    assert labels_of(atoms) == GLUCOSE
    assert all(b["stereo"] == 0 for b in bonds)
    assert notes == {plugin.LABELLED_STEREO: 5}


def test_haworth_anomers_differ_at_c1_only(plugin):
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    document["atoms"][0]["stereo"]["winding"] = "ccw"
    atoms, _, _, _ = plugin.convert(document)
    assert labels_of(atoms) == {**GLUCOSE, 1: "R"}


def test_winding_follows_the_listed_neighbour_order(plugin):
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    # Swapping two neighbours and the winding describes the same centre.
    document["atoms"][0]["stereo"] = {"winding": "ccw", "neighbors": [2, 6, 7]}
    document["bonds"].reverse()
    atoms, _, _, _ = plugin.convert(document)
    assert labels_of(atoms) == GLUCOSE


def test_haworth_with_drawn_ring_hydrogens(plugin):
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    for key in GLUCOSE:
        carbon = document["atoms"][key - 1]
        carbon["stereo"]["neighbors"].append(100 + key)
        x, y = carbon["position"]["x"], carbon["position"]["y"]
        document["atoms"].append(atom(100 + key, "H", x + 5, y - 30))
        document["bonds"].append(bond(key, 100 + key))
    atoms, _, _, _ = plugin.convert(document)
    assert labels_of(atoms) == GLUCOSE


def test_fischer_projection_keeps_its_stereocentre(plugin):
    pytest.importorskip("rdkit")
    # D-glyceraldehyde: CHO up, OH right, CH2OH down, H left; it is R.
    document = drawing(
        [
            atom(1, stereo={"winding": "ccw", "neighbors": [2, 3, 4, 5]}),
            atom(2, y=-42),
            atom(3, "O", 42),
            atom(4, y=42),
            atom(5, "H", -42),
            atom(6, "O", 36, -63),
            atom(7, "O", 36, 63),
        ],
        [bond(1, key, projection=True) for key in (2, 3, 4, 5)]
        + [bond(2, 6, 2), bond(4, 7)],
    )
    atoms, _, _, _ = plugin.convert(document)
    assert labels_of(atoms) == {1: "R"}


def test_wedged_centres_get_no_label(plugin):
    pytest.importorskip("rdkit")
    document = drawing(
        [
            atom(1, stereo={"winding": "cw", "neighbors": [2, 3, 4]}),
            atom(2, "F", 42),
            atom(3, "Cl", -21, 36),
            atom(4, "Br", -21, -36),
        ],
        [bond(1, 2, 1, "wedge"), bond(1, 3), bond(1, 4)],
    )
    atoms, bonds, _, notes = plugin.convert(document)
    assert labels_of(atoms) == {}
    assert bonds[0]["stereo"] == 1
    assert not notes


def test_centre_with_a_skipped_neighbour_is_reported(plugin):
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    document["atoms"][8]["element"] = "*"  # O3 becomes a placeholder
    atoms, _, _, notes = plugin.convert(document)
    assert 3 not in labels_of(atoms)
    assert notes[plugin.UNREAD_STEREO] == 1


def test_labels_that_depend_on_each_other_are_not_guessed(plugin):
    """In an inositol every letter depends on the other centres."""
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    document["atoms"][5] = atom(
        6, "C", 37.8, -37.8, stereo={"winding": "cw", "neighbors": [5, 1, 12]}
    )
    document["atoms"][10]["element"] = "O"
    document["atoms"][11]["position"] = {"x": 37.8, "y": -79.8}
    document["bonds"][-1] = bond(6, 12)
    atoms, _, _, notes = plugin.convert(document)
    assert labels_of(atoms) == {}
    assert notes == {plugin.UNREAD_STEREO: 6}


def test_perspective_drawing_without_a_configuration_is_reported(plugin):
    pytest.importorskip("rdkit")
    document = haworth_glucose()
    for raw in document["atoms"]:
        raw["stereo"] = None
    atoms, _, _, notes = plugin.convert(document)
    assert labels_of(atoms) == {}
    assert notes == {plugin.UNDEFINED_STEREO: 5}


def test_stereocentres_are_reported_without_rdkit(plugin, monkeypatch):
    monkeypatch.setitem(sys.modules, "rdkit", None)
    atoms, _, _, notes = plugin.convert(haworth_glucose())
    assert labels_of(atoms) == {}
    assert notes == {plugin.UNREAD_STEREO: 5}


@pytest.mark.parametrize(
    "stereo", [None, "cw", {"winding": "up"}, {"winding": "cw", "neighbors": None}]
)
def test_unusable_stereo_fields_are_ignored(plugin, stereo):
    atoms, _, _ = plugin.parse_rsk(drawing([atom(1, stereo=stereo)]))
    assert atoms[0]["winding"] is None


@pytest.mark.parametrize(
    "atoms, bonds, changed",
    [
        ([atom(1, "Fe", explicit_h=2, no_implicit=True)], [], 1),
        ([atom(1, no_implicit=True), atom(2, x=42)], [bond(1, 2)], 1),
        # The count RDKit gives anyway, and a label that is no element.
        ([atom(1, "N", explicit_h=2, no_implicit=True), atom(2)], [bond(1, 2)], 0),
        ([atom(1, "N", explicit_h=1), atom(2, "Fe")], [], 0),
        ([atom(1, "Xyz"), atom(2, "Ti", explicit_h=1, no_implicit=True)], [], 1),
        # A carbene: the radical electrons already say it.
        ([atom(1, explicit_h=2, no_implicit=True, radical_electrons=2)], [], 0),
    ],
)
def test_changed_hydrogen_counts_are_reported(plugin, atoms, bonds, changed):
    pytest.importorskip("rdkit")
    _, _, _, notes = plugin.convert(drawing(atoms, bonds))
    assert notes == ({plugin.CHANGED_HYDROGENS: changed} if changed else {})


def test_cyclopentadienyl_hydrogens_are_not_reported(plugin):
    pytest.importorskip("rdkit")
    _, _, _, notes = plugin.convert(drawing(*cyclopentadienyl()))
    assert notes[plugin.CHANGED_HYDROGENS] == 0


def test_labels_reach_the_editor(plugin, qt_stub, tmp_path):
    pytest.importorskip("rdkit")
    path = tmp_path / "glucose.rsk"
    path.write_text(json.dumps(haworth_glucose()), encoding="utf-8")
    context = FakeContext()
    plugin.initialize(context)
    context.openers[".rsk"](str(path))
    assert context.scene.labels == {key - 1: rs for key, rs in GLUCOSE.items()}
    assert "5 stereocentres" in context.messages[-1]


def test_unread_stereocentres_get_a_warning(plugin, qt_stub, monkeypatch):
    warnings = []
    monkeypatch.setattr(plugin, "_warn", warnings.append)
    monkeypatch.setitem(sys.modules, "rdkit", None)
    qt_stub.mime = FakeMime(
        {"dev.reshiki.drawing": json.dumps(haworth_glucose()).encode()}
    )
    context = FakeContext()
    plugin.initialize(context)
    plugin.paste_from_clipboard()
    assert len(context.scene.atoms) == 12
    assert "5 stereocentre" in warnings[0]


HAWORTH_FIXTURE = RESHIKI / "tests" / "fixtures" / "haworth-original-documents.json"
HAWORTH_IDENTITIES = RESHIKI / "assets" / "haworth-sugars.json"


@pytest.mark.skipif(
    not (
        HAWORTH_FIXTURE.is_file()
        and HAWORTH_IDENTITIES.is_file()
        and HOST_SOURCE.is_dir()
    ),
    reason="needs ReShiki and python_molecular_editor beside this repository",
)
def test_reshiki_sugar_templates_become_the_right_sugars(plugin, monkeypatch):
    """ReShiki's own sugars, read by the host, against their PubChem identities."""
    Chem = pytest.importorskip("rdkit.Chem")
    monkeypatch.syspath_prepend(str(HOST_SOURCE))
    MolecularData = pytest.importorskip("moleditpy.core.molecular_data").MolecularData
    identities = {
        Chem.CanonSmiles(row["smiles"]): row["name"]
        for row in json.loads(HAWORTH_IDENTITIES.read_text(encoding="utf-8"))
    }
    documents = json.loads(HAWORTH_FIXTURE.read_text(encoding="utf-8"))
    names = set()
    for document in documents:
        atoms, bonds, positions, _ = plugin.convert(document)
        data = MolecularData()
        ids = {}
        for a in atoms:
            ids[a["id"]] = data.add_atom(a["symbol"], positions[a["id"]], a["charge"])
            if "rs" in a:
                data.atoms[ids[a["id"]]]["rs"] = a["rs"]
        for b in bonds:
            data.add_bond(ids[b["a"]], ids[b["b"]], b["order"], b["stereo"])
        block = Chem.MolToMolBlock(data.to_rdkit_mol(use_2d_stereo=False))
        names.add(identities[Chem.MolToSmiles(Chem.MolFromMolBlock(block))])
    assert len(names) == len(documents)
