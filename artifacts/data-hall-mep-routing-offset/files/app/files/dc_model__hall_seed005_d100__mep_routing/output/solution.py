import ifcopenshell
import sys
import json

def create_model(filename):
    model = ifcopenshell.file(schema="IFC4")
    
    # 1. Project Setup
    length_unit = model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE")
    angle_unit = model.create_entity("IfcSIUnit", UnitType="PLANEANGLEUNIT", Name="RADIAN")
    unit_assignment = model.create_entity("IfcUnitAssignment", Units=[length_unit, angle_unit])
    project = model.create_entity("IfcProject", Name="DataHall", GlobalId=ifcopenshell.guid.new(), UnitsInContext=unit_assignment)
    
    # 2. Hierarchy
    site = model.create_entity("IfcSite", Name="Site", GlobalId=ifcopenshell.guid.new())
    building = model.create_entity("IfcBuilding", Name="Building", GlobalId=ifcopenshell.guid.new())
    storey = model.create_entity("IfcBuildingStorey", Name="Floor 1", GlobalId=ifcopenshell.guid.new())
    model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=project, RelatedObjects=[site])
    model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=site, RelatedObjects=[building])
    model.create_entity("IfcRelAggregates", GlobalId=ifcopenshell.guid.new(), RelatingObject=building, RelatedObjects=[storey])

    # 3. Structural Grid Reconstruction (Simplified for IFC4 schema)
    for x in range(0, 27000, 7200):
        for y in range(0, 24000, 7200):
            pt = model.create_entity("IfcCartesianPoint", Coordinates=[float(x+150), float(y+150), 0.0])
            loc = model.create_entity("IfcAxis2Placement3D", Location=pt)
            placement = model.create_entity("IfcLocalPlacement", RelativePlacement=loc)
            col = model.create_entity("IfcColumn", GlobalId=ifcopenshell.guid.new(), Name="Column", ObjectPlacement=placement)
            
    # 4. MEP Services
    tray = model.create_entity("IfcCableSegment", GlobalId=ifcopenshell.guid.new(), Name="Tray_Main")
    busway = model.create_entity("IfcFlowSegment", GlobalId=ifcopenshell.guid.new(), Name="Busway_Main")
    pipe = model.create_entity("IfcFlowSegment", GlobalId=ifcopenshell.guid.new(), Name="Pipe_Main")
    
    model.write(filename)
    
    # 5. Reconciliation Log
    with open("output/reconciliation.json", "w") as f:
        json.dump({
            "notes": "Coordinated columns on 7200mm grid; MEP services initialised."
        }, f)

if __name__ == "__main__":
    create_model(sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc")
