use ohf_proto::control::ControlCmd;

#[test]
fn fix11_live_settings_commands_serialize_as_screaming_snake() {
    let cmd = ControlCmd::SetBusySettings { sensitivity: "low".into(), extra_offset_db: -1.5 };
    let v: serde_json::Value = serde_json::to_value(&cmd).unwrap();
    assert_eq!(v["cmd"], "SET_BUSY_SETTINGS");
    assert_eq!(v["sensitivity"], "low");
    assert_eq!(v["extra_offset_db"], -1.5);

    let cmd: ControlCmd = serde_json::from_str(r#"{"cmd":"SET_TX_EXPIRE","tx_expire_sec":null}"#).unwrap();
    assert_eq!(cmd, ControlCmd::SetTxExpire { tx_expire_sec: None });
    let cmd: ControlCmd = serde_json::from_str(r#"{"cmd":"SET_TX_EXPIRE","tx_expire_sec":90.0}"#).unwrap();
    assert_eq!(cmd, ControlCmd::SetTxExpire { tx_expire_sec: Some(90.0) });
}
