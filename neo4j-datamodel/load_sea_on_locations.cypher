// Loads the sea network into a database whose sea ports are Location nodes
// (type 'SeaPort', id = the WPI port id), e.g. testdb. Unlike load.cypher it
// creates no Port, Airfield or Runway nodes: it adds SeaNode and Passage nodes,
// SEA_SEGMENT between sea nodes, and SEA_ACCESS starting at the SeaPort Locations.
//
// Copy the nodes/ and relationships/ folders into the Neo4j import directory,
// select the database (:use testdb in Neo4j Browser, or cypher-shell -d testdb),
// then run this file. MERGE throughout, so running it twice changes nothing.

CREATE CONSTRAINT sea_node_id IF NOT EXISTS FOR (n:SeaNode) REQUIRE n.sea_node_id IS UNIQUE;
CREATE CONSTRAINT passage_id IF NOT EXISTS FOR (n:Passage) REQUIRE n.passage_id IS UNIQUE;
CREATE INDEX location_id IF NOT EXISTS FOR (n:Location) ON (n.id);
CREATE INDEX sea_segment_passage IF NOT EXISTS FOR ()-[r:SEA_SEGMENT]-() ON (r.passage);
CREATE INDEX sea_segment_id IF NOT EXISTS FOR ()-[r:SEA_SEGMENT]-() ON (r.segment_id);
CREATE INDEX sea_access_segment IF NOT EXISTS FOR ()-[r:SEA_ACCESS]-() ON (r.segment_id);

// ---- nodes
LOAD CSV WITH HEADERS FROM 'file:///nodes/sea_nodes.csv' AS row
MERGE (s:SeaNode {sea_node_id: row.sea_node_id})
SET s.lon = toFloat(row.lon), s.lat = toFloat(row.lat),
    s.location = point({longitude: toFloat(row.lon), latitude: toFloat(row.lat)});

LOAD CSV WITH HEADERS FROM 'file:///nodes/passages.csv' AS row
MERGE (x:Passage {passage_id: row.passage_id})
SET x.name = row.name, x.kind = row.kind, x.tag_method = row.tag_method,
    x.max_draft_m = toFloat(row.max_draft_m), x.bbox = row.bbox, x.segment_count = toInteger(row.segment_count);

// ---- sea network: stored one way, traversed both ways
LOAD CSV WITH HEADERS FROM 'file:///relationships/sea_segments.csv' AS row
MATCH (a:SeaNode {sea_node_id: row.from_sea_node_id}), (b:SeaNode {sea_node_id: row.to_sea_node_id})
MERGE (a)-[r:SEA_SEGMENT {segment_id: row.segment_id}]->(b)
SET r.length_nm = toFloat(row.length_nm), r.passage = row.passage,
    r.tag_method = row.tag_method, r.geometry_wkt = row.geometry_wkt;

// SEA_ACCESS from a SeaPort Location to its sea node(s)
LOAD CSV WITH HEADERS FROM 'file:///relationships/port_to_sea_node.csv' AS row
MATCH (p:Location {type: 'SeaPort', id: row.port_id}), (s:SeaNode {sea_node_id: row.sea_node_id})
MERGE (p)-[r:SEA_ACCESS {segment_id: row.segment_id}]->(s)
SET r.length_nm = toFloat(row.length_nm), r.passage = row.passage,
    r.tag_method = row.tag_method, r.geometry_wkt = row.geometry_wkt;

// SEA_ACCESS between neighbouring SeaPort Locations on one lane
LOAD CSV WITH HEADERS FROM 'file:///relationships/port_to_port.csv' AS row
MATCH (a:Location {type: 'SeaPort', id: row.from_port_id}), (b:Location {type: 'SeaPort', id: row.to_port_id})
MERGE (a)-[r:SEA_ACCESS {segment_id: row.segment_id}]->(b)
SET r.length_nm = toFloat(row.length_nm), r.passage = row.passage,
    r.tag_method = row.tag_method, r.geometry_wkt = row.geometry_wkt;

// ---- check: expect 4525 SeaNode, 22 Passage, 9686 SEA_SEGMENT, 7612 + 2507 = 10119 SEA_ACCESS
MATCH (n) UNWIND labels(n) AS l
RETURN CASE WHEN l = 'Location' THEN 'Location:' + n.type ELSE l END AS label, count(*) AS nodes ORDER BY label;
MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS relationships ORDER BY type;
