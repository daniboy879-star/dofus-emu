"""Release wiring checks that run without a .NET installation.

Actual SDK compilation/publishing is a separate Windows CI job. These checks
catch incomplete source moves and broken installer resource contracts before
the native toolchains are needed.
"""

import os
from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"


def windows_sources(project: Path) -> list[str]:
    """Select the literal compile items used by these SDK projects on Windows."""
    root = ET.parse(project).getroot()
    result = []
    for group in root.findall("ItemGroup"):
        condition = group.get("Condition", "")
        if condition and condition != "'$(TargetFramework)' == 'net10.0-windows'":
            continue
        result.extend(item.attrib["Include"] for item in group.findall("Compile"))
    return result


class BuildLayoutTests(unittest.TestCase):
    def test_bootstrap_compiles_every_builder_partial(self):
        batch = (ROOT / "compile.bat").read_text(encoding="utf-8")
        command = next(line for line in batch.splitlines() if line.startswith("%CSC% "))
        named = set(re.findall(r"builder\\([A-Za-z0-9_.]+\.cs)", command))
        actual = {path.name for path in (ROOT / "builder").glob("Program*.cs")}
        self.assertGreaterEqual(len(actual), 4)
        self.assertEqual(named, actual)

    def test_project_sources_exist_with_exact_case(self):
        for name in ("Desktop", "Installer", "Uninstaller"):
            project = DESKTOP / ("DofusFarm.%s.csproj" % name)
            sources = windows_sources(project)
            with self.subTest(project=project.name):
                self.assertTrue(sources)
                self.assertEqual(len(sources), len(set(sources)))
                for source in sources:
                    # MSBuild accepts backslashes and linked sources outside desktop/.
                    # Normalize lexically so an insensitive filesystem cannot fix casing.
                    path = Path(os.path.normpath(DESKTOP / source.replace("\\", "/")))
                    self.assertTrue(path.is_file(), source)
                    parent = ROOT
                    for part in path.relative_to(ROOT).parts:
                        self.assertIn(part, {p.name for p in parent.iterdir()}, source)
                        parent = parent / part

    def test_entrypoints_are_separate_and_windows_checkout_safe(self):
        sources = {name: windows_sources(DESKTOP / ("DofusFarm.%s.csproj" % name))
                   for name in ("Desktop", "Installer", "Uninstaller")}
        expected = {"Desktop": "program.cs", "Installer": "InstallerProgram.cs",
                    "Uninstaller": "uninstaller.cs"}
        for name, entry in expected.items():
            self.assertIn(entry, sources[name])
            for other in set(expected.values()) - {entry}:
                self.assertNotIn(other, sources[name])
        paths = [p.relative_to(DESKTOP).as_posix() for p in DESKTOP.rglob("*.cs")
                 if "obj" not in p.parts and "bin" not in p.parts]
        self.assertEqual(len(paths), len({p.casefold() for p in paths}))

    def test_extracted_installer_and_shared_core_are_included(self):
        sources = set(windows_sources(DESKTOP / "DofusFarm.Installer.csproj"))
        required = {"InstallerProgram.cs", "InstallerEngine.cs", "InstallerForm.cs",
                    "FarmEngine.cs", "DeviceProfile.cs", "InstanceModel.cs",
                    "Platform.cs", "PlatformPaths.cs", "AppConfig.cs", "ProgressBar.cs"}
        self.assertFalse(required - sources, sorted(required - sources))
        host = set(windows_sources(DESKTOP / "DofusFarm.Desktop.csproj"))
        self.assertTrue({"AiSettings.cs", "AiPanel.cs", "InstanceEditorDialog.cs",
                         "CloneDialog.cs", "DeviceProfile.cs", "InstanceModel.cs"} <= host)

    def test_installer_resource_names_match_the_runtime_reader(self):
        project = ET.parse(DESKTOP / "DofusFarm.Installer.csproj").getroot()
        embedded = {item.attrib["LogicalName"]
                    for item in project.findall(".//EmbeddedResource")}
        engine = (DESKTOP / "InstallerEngine.cs").read_text(encoding="utf-8")
        consumed = set(re.findall(r'GetManifestResourceStream\("([^"]+)"\)', engine))
        self.assertEqual(embedded, consumed)
        self.assertIn("DofusPayload.zip", embedded)

    def test_side_by_side_projects_do_not_share_nuget_assets(self):
        props = ET.parse(DESKTOP / "Directory.Build.props").getroot()
        intermediate = props.findtext(".//BaseIntermediateOutputPath")
        self.assertIn("$(MSBuildProjectName)", intermediate)


if __name__ == "__main__":
    unittest.main()
