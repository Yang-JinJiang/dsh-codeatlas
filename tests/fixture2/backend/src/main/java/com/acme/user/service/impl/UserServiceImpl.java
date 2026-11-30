package com.acme.user.service.impl;

import com.acme.user.mapper.UserMapper;
import com.acme.user.service.UserService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import java.util.List;

@Service
public class UserServiceImpl implements UserService {

    @Autowired
    private UserMapper userMapper;

    @Override
    public List<Object> page(Integer page, Integer size) {
        int offset = (page - 1) * size;
        return userMapper.selectPage(offset, size);
    }

    @Override
    public Object findById(Long id) {
        return userMapper.selectById(id);
    }

    @Override
    public Object save(Object dto) {
        userMapper.insertOne(dto);
        return dto;
    }
}
