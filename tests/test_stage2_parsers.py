"""Stage 2 tests: multi-language AST, Qt (.ui/.qrc), and Visual Studio (.sln/.vcxproj/.csproj) parsers."""

from __future__ import annotations

from graphmaker.parsers import parse_source


def test_cpp_qt_parser() -> None:
    code = """
#pragma once
#include <QWidget>
#include "ui_core/RatioPanelManager.h"

namespace app {

class MainPanel : public QWidget {
    Q_OBJECT
public:
    MainPanel(QWidget* parent = nullptr);
    void setupLayout();

signals:
    void ratioChanged(double value);

private slots:
    void onApplyClicked();
};

void MainPanel::setupLayout() {
    auto* mgr = createManager();
    connect(this, &MainPanel::ratioChanged, this, &MainPanel::onApplyClicked);
    mgr->updateRatio(0.5);
}

TEST(MainPanelTests, RatioDefaults) {
    setupLayout();
}

} // namespace app
"""
    parsed = parse_source("src/MainPanel.cpp", "cpp", code)
    qnames = {s.qualified_name: s for s in parsed.symbols}
    assert "app::MainPanel" in qnames
    assert qnames["app::MainPanel"].extra.get("q_object") is True
    assert "app::MainPanel::setupLayout" in qnames
    assert qnames["app::MainPanel::ratioChanged"].kind == "signal"
    assert qnames["app::MainPanel::onApplyClicked"].kind == "slot"
    assert any(s.is_test and "MainPanelTests.RatioDefaults" in s.name for s in parsed.symbols)

    includes = [e.dst_raw_name for e in parsed.edges if e.edge_type == "includes"]
    assert "QWidget" in includes
    assert "ui_core/RatioPanelManager.h" in includes

    inherits = [e.dst_raw_name for e in parsed.edges if e.edge_type == "inherits"]
    assert "QWidget" in inherits

    qt_connects = [e.dst_raw_name for e in parsed.edges if e.edge_type == "qt_connect"]
    assert "MainPanel::ratioChanged" in qt_connects
    assert "MainPanel::onApplyClicked" in qt_connects

    calls = [e.dst_raw_name for e in parsed.edges if e.edge_type == "calls"]
    assert "createManager" in calls
    assert any("updateRatio" in c for c in calls)


def test_qt_ui_and_qrc_parsers() -> None:
    ui_xml = """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>RegSchemeForm</class>
 <widget class="QWidget" name="RegSchemeForm">
  <widget class="NumericUpDown" name="spinGain"/>
  <widget class="QPushButton" name="btnSave"/>
 </widget>
 <customwidgets>
  <customwidget>
   <class>NumericUpDown</class>
   <extends>QWidget</extends>
   <header>ui_core/NumericUpDown.h</header>
  </customwidget>
 </customwidgets>
 <resources>
  <include location="icons.qrc"/>
 </resources>
 <connections>
  <connection>
   <sender>btnSave</sender>
   <signal>clicked()</signal>
   <receiver>RegSchemeForm</receiver>
   <slot>onSave()</slot>
  </connection>
 </connections>
</ui>
"""
    parsed_ui = parse_source("forms/RegSchemeForm.ui", "qt_ui", ui_xml)
    names = {s.name: s.kind for s in parsed_ui.symbols}
    assert names["RegSchemeForm"] == "widget"
    assert names["spinGain"] == "ui_object"
    assert names["btnSave"] == "ui_object"

    edge_pairs = {(e.edge_type, e.dst_raw_name) for e in parsed_ui.edges}
    assert ("promotes_class", "NumericUpDown") in edge_pairs
    assert ("includes", "ui_core/NumericUpDown.h") in edge_pairs
    assert ("includes", "icons.qrc") in edge_pairs
    assert ("qt_connect", "RegSchemeForm::onSave") in edge_pairs

    qrc_xml = """<RCC>
 <qresource prefix="/icons">
  <file alias="save.svg">assets/save.svg</file>
 </qresource>
</RCC>"""
    parsed_qrc = parse_source("forms/icons.qrc", "qt_qrc", qrc_xml)
    assert any(s.qualified_name == ":/icons/save.svg" and s.kind == "resource" for s in parsed_qrc.symbols)


def test_vs_sln_vcxproj_and_csproj_parsers() -> None:
    sln = '''
Microsoft Visual Studio Solution File, Format Version 12.00
Project("{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}") = "scheme_ui", "Source_REGSCHEME\\scheme_ui\\scheme_ui.vcxproj", "{11111111-2222-3333-4444-555555555555}"
EndProject
'''
    parsed_sln = parse_source("Augur.sln", "vs_sln", sln)
    assert any(
        e.edge_type == "project_ref" and e.dst_raw_name == "Source_REGSCHEME/scheme_ui/scheme_ui.vcxproj"
        for e in parsed_sln.edges
    )

    vcxproj = """<?xml version="1.0" encoding="utf-8"?>
<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <PropertyGroup><ProjectName>scheme_ui</ProjectName></PropertyGroup>
  <Import Project="..\\..\\Properties\\QtCommon.props" />
  <ItemGroup>
    <ClCompile Include="MainPanel.cpp" />
    <QtUic Include="RegSchemeForm.ui" />
    <ProjectReference Include="..\\scheme_core\\scheme_core.vcxproj" />
  </ItemGroup>
</Project>
"""
    parsed_vcx = parse_source("Source_REGSCHEME/scheme_ui/scheme_ui.vcxproj", "vs_vcxproj", vcxproj)
    assert any(s.name == "scheme_ui" and s.kind == "project" for s in parsed_vcx.symbols)
    edge_pairs = {(e.edge_type, e.dst_raw_name) for e in parsed_vcx.edges}
    assert ("includes", "Properties/QtCommon.props") in edge_pairs
    assert ("includes", "Source_REGSCHEME/scheme_ui/MainPanel.cpp") in edge_pairs
    assert ("project_ref", "Source_REGSCHEME/scheme_core/scheme_core.vcxproj") in edge_pairs

    csproj = """<Project Sdk="Microsoft.NET.Sdk">
  <ItemGroup>
    <ProjectReference Include="..\\Core\\Core.csproj" />
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
  </ItemGroup>
</Project>"""
    parsed_cs = parse_source("App/App.csproj", "vs_csproj", csproj)
    cs_edges = {(e.edge_type, e.dst_raw_name) for e in parsed_cs.edges}
    assert ("project_ref", "Core/Core.csproj") in cs_edges
    assert ("imports", "Newtonsoft.Json") in cs_edges


def test_python_parser() -> None:
    code = '''
import os
from billing.core import Gateway

class ChargeService(Gateway):
    """Handles payments."""
    def charge(self, amount: int) -> bool:
        return self.send_request(amount)

def test_charge():
    svc = ChargeService()
    svc.charge(100)
'''
    parsed = parse_source("billing/service.py", "python", code)
    syms = {s.qualified_name: s for s in parsed.symbols}
    assert "ChargeService" in syms
    assert "ChargeService.charge" in syms
    assert syms["test_charge"].is_test is True
    assert any(e.edge_type == "inherits" and e.dst_raw_name == "Gateway" for e in parsed.edges)
    assert any(e.edge_type == "imports" and e.dst_raw_name == "billing.core" for e in parsed.edges)
    assert any(e.edge_type == "calls" and e.dst_raw_name == "svc.charge" for e in parsed.edges)


def test_typescript_and_tsx_parser() -> None:
    code = """
import { GraphNode } from './types';

export interface Renderer {
  draw(node: GraphNode): void;
}

export class CanvasRenderer extends BaseView implements Renderer {
  draw(node: GraphNode) {
    renderCircle(node);
  }
}

export const helper = (x: number) => compute(x);
"""
    parsed = parse_source("ui/src/CanvasRenderer.tsx", "tsx", code)
    syms = {s.name: s for s in parsed.symbols}
    assert syms["Renderer"].kind == "interface"
    assert syms["CanvasRenderer"].kind == "class"
    assert syms["draw"].kind == "method"
    assert syms["helper"].kind == "function"
    assert any(e.edge_type == "imports" and e.dst_raw_name == "./types" for e in parsed.edges)
    assert any(e.edge_type == "inherits" and e.dst_raw_name == "BaseView" for e in parsed.edges)
    assert any(e.edge_type == "implements" and e.dst_raw_name == "Renderer" for e in parsed.edges)
    assert any(e.edge_type == "calls" and e.dst_raw_name == "renderCircle" for e in parsed.edges)


def test_csharp_go_rust_java_parsers() -> None:
    # C#
    cs_code = """
using System;
namespace Demo.Billing;
public class OrderService : IOrderService {
    [Fact]
    public void PlaceOrder() { SaveOrder(); }
}
"""
    cs = parse_source("OrderService.cs", "csharp", cs_code)
    assert any(s.qualified_name == "Demo.Billing.OrderService" for s in cs.symbols)
    assert any(s.name == "PlaceOrder" and s.is_test for s in cs.symbols)
    assert any(e.edge_type == "implements" and e.dst_raw_name == "IOrderService" for e in cs.edges)

    # Go
    go_code = """
package billing
import "fmt"
type Engine struct{}
func (e *Engine) Run() { fmt.Println("ok") }
func TestRun() { e := Engine{}; e.Run() }
"""
    go = parse_source("engine.go", "go", go_code)
    assert any(s.qualified_name == "billing.Engine" and s.kind == "struct" for s in go.symbols)
    assert any(s.qualified_name == "billing.Engine.Run" and s.kind == "method" for s in go.symbols)
    assert any(s.name == "TestRun" and s.is_test for s in go.symbols)
    assert any(e.edge_type == "imports" and e.dst_raw_name == "fmt" for e in go.edges)

    # Rust
    rs_code = """
use std::fmt;
pub trait Runner { fn run(&self); }
pub struct Worker;
impl Runner for Worker {
    fn run(&self) { execute(); }
}
#[test]
fn test_worker() { execute(); }
"""
    rs = parse_source("src/worker.rs", "rust", rs_code)
    assert any(s.name == "Runner" and s.kind == "trait" for s in rs.symbols)
    assert any(s.qualified_name == "Worker::run" for s in rs.symbols)
    assert any(s.name == "test_worker" and s.is_test for s in rs.symbols)
    assert any(e.edge_type == "implements" and e.dst_raw_name == "Runner" for e in rs.edges)

    # Java
    java_code = """
package com.demo;
import java.util.List;
public class RepoService extends BaseService implements IRepo {
    @Test
    public void verify() { fetchAll(); }
}
"""
    jv = parse_source("RepoService.java", "java", java_code)
    assert any(s.qualified_name == "com.demo.RepoService" for s in jv.symbols)
    assert any(s.name == "verify" and s.is_test for s in jv.symbols)
    assert any(e.edge_type == "inherits" and e.dst_raw_name == "BaseService" for e in jv.edges)
    assert any(e.edge_type == "implements" and e.dst_raw_name == "IRepo" for e in jv.edges)
