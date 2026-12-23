// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

// Project Rio: a free look camera that jumps between fixed positions, for broadcasts.

#pragma once

#include "Common/ChunkFile.h"
#include "Common/Matrix.h"

#include "VideoCommon/FreeLookCamera.h"

class RioCamController final : public CameraControllerInput
{
public:
  Common::Matrix44 GetView() const override
  {
    if (use_mat) { return m_mat; }
    return Common::Matrix44::FromQuaternion(m_rotate_quat) *
           Common::Matrix44::Translate(m_position);
  }

  void MoveVertical(float amt) override
  {
    if (amt > 0){ // Dugout
      use_mat = true;
      m_mat = Common::Matrix44::FromArray({0.545977f,-0.253666f,-0.798475f,-16.638653f,
                                           -0.061070f,0.938476f,-0.339901f,-1.409028f,
                                           0.835570f,0.234341f,0.496894f,-26.413183f,
                                           0.000000f,0.000000f,0.000000f,1.000000f});

    }
    else { //LF Pole
      use_mat = true;
      m_mat = Common::Matrix44::FromArray({-0.542877f,-0.241105f,-0.804458f,-26.235294f,
                                           0.000098f,0.957884f,-0.287154f,-1.449248f,
                                           0.839813f,-0.155968f,-0.519989f,-83.894585f,
                                           0.000000f,0.000000f,0.000000f,1.000000f});
    }
  }

  void MoveHorizontal(float amt) override
  {
    if (amt > 0){ //Directly behind HP
      use_mat = false;
      m_rotation.x = 0.357953f;
      m_rotation.y = 0.000000f;
      m_rotation.z = 0.000000f;

      m_position.x = 0.000000f;
      m_position.y = -4.889825f;
      m_position.z = 0.288412f;
    }
    else { //RF Grandstand
      use_mat = true;
      m_mat = Common::Matrix44::FromArray({-0.762376f,0.180257f,0.621523f,24.537916f,
                                           -0.111071f,0.909723f,-0.400084f,-5.326676f,
                                           -0.637532f,-0.374047f,-0.673530f,-115.002136f,
                                           0.000000f,0.000000f,0.000000f,1.000000f});
    }

    using Common::Quaternion;
    m_rotate_quat =
        (Quaternion::RotateX(m_rotation.x) * Quaternion::RotateY(m_rotation.y)).Normalized();
  }

  void MoveForward(float amt) override
  {
    use_mat = false;
    if (amt > 0){ // Over the pitcher shoulder
      m_rotation.x = -0.333371f;
      m_rotation.y =  3.147738f;
      m_rotation.z = -0.000247f;
      m_position.x =  2.287449f;
      m_position.y =  7.688197f;
      m_position.z = 37.479488f;
    }
    else{ // High above the plate, looking down
      m_rotation.x = -0.081675f;
      m_rotation.y = 0.000000f;
      m_rotation.z = 0.000000f;

      m_position.x = 0.000000f;
      m_position.y = 6.358200f;
      m_position.z = -19.586224f;
    }
    using Common::Quaternion;
    m_rotate_quat =
        (Quaternion::RotateX(m_rotation.x) * Quaternion::RotateY(m_rotation.y)).Normalized();
  }

  void Rotate(const Common::Vec3& amt) override
  {
    if (amt.Length() == 0)
      return;
    
    use_mat = true;
    m_mat = Common::Matrix44::FromArray({-0.518640f,0.215621f,0.827358f,28.380379f,
                                         -0.149931f,0.929747f,-0.336291f,-12.713995f,
                                         -0.841743f,-0.298461f,-0.449876f,-82.801498f,
                                         0.000000f,0.000000f,0.000000f,1.000000f});
  }

  void Rotate(const Common::Quaternion& quat) override
  {
    Rotate(Common::FromQuaternionToEuler(quat));
  }

  void Reset() override
  {
    use_mat = false;
    CameraControllerInput::Reset();
    m_position = Common::Vec3{};
    m_rotation = Common::Vec3{};
    m_rotate_quat = Common::Quaternion::Identity();
  }

  void DoState(PointerWrap& p) override
  {
    CameraControllerInput::DoState(p);
    p.Do(m_rotation);
    p.Do(m_rotate_quat);
    p.Do(m_position);
  }

private:
  Common::Vec3 m_rotation = Common::Vec3{};
  Common::Quaternion m_rotate_quat = Common::Quaternion::Identity();
  Common::Vec3 m_position = Common::Vec3{};

  //Matrix used to get certain views
  Common::Matrix44 m_mat = Common::Matrix44::Identity();
  bool use_mat = false;
};
