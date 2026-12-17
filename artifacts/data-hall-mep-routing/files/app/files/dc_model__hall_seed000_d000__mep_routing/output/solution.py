import ifcopenshell
import ifcopenshell.api
import sys
import uuid

def create_guid():
    return ifcopenshell.guid.compress(uuid.uuid4().hex)

def create_ifc(output_path):
    model = ifcopenshell.file(schema="IFC4")
    
    # Project
    project = model.createIfcProject(GlobalId=create_guid(), Name="DataHall_Project")
    model.createIfcUnitAssignment(Units=[
        model.createIfcSIUnit(UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE"),
        model.createIfcSIUnit(UnitType="PLANEANGLEUNIT", Name="RADIAN")
    ])
    
    # Context
    context = model.createIfcGeometricRepresentationContext(
        ContextIdentifier="Body",
        ContextType="Model",
        CoordinateSpaceDimension=3,
        Precision=1.0e-5,
        WorldCoordinateSystem=model.createIfcAxis2Placement3D(Location=model.createIfcCartesianPoint([0.0, 0.0, 0.0]))
    )
    
    # Hierarchy
    site = model.createIfcSite(GlobalId=create_guid(), Name="Site")
    building = model.createIfcBuilding(GlobalId=create_guid(), Name="Building")
    storey = model.createIfcBuildingStorey(GlobalId=create_guid(), Name="Plenum")
    
    model.createIfcRelAggregates(GlobalId=create_guid(), RelatedObjects=[site], RelatingObject=project)
    model.createIfcRelAggregates(GlobalId=create_guid(), RelatedObjects=[building], RelatingObject=site)
    model.createIfcRelAggregates(GlobalId=create_guid(), RelatedObjects=[storey], RelatingObject=building)
    
    # Geometry Helper
    def create_box_rep(w, d, h):
        return model.createIfcShapeRepresentation(
            ContextOfItems=context,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=[model.createIfcExtrudedAreaSolid(
                model.createIfcRectangleProfileDef(ProfileType="AREA", XDim=float(w), YDim=float(d)),
                model.createIfcAxis2Placement3D(Location=model.createIfcCartesianPoint([0.0, 0.0, 0.0])),
                model.createIfcDirection([0.0, 0.0, 1.0]),
                Depth=float(h)
            )]
        )

    # Place racks
    for row in range(8):
        for col in range(16):
            x, y = float(row * 3000), float(col * 1500)
            placement = model.createIfcLocalPlacement(
                RelativePlacement=model.createIfcAxis2Placement3D(Location=model.createIfcCartesianPoint([x, y, 0.0]))
            )
            rack = model.createIfcFurniture(GlobalId=create_guid(), Name=f"Rack_{row}_{col}", ObjectType="Rack", ObjectPlacement=placement)
            rack.Representation = model.createIfcProductDefinitionShape(Representations=[create_box_rep(600, 1200, 2000)])
            model.createIfcRelContainedInSpatialStructure(GlobalId=create_guid(), RelatedElements=[rack], RelatingStructure=storey)

    model.write(output_path)

if __name__ == "__main__":
    create_ifc(sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc")
