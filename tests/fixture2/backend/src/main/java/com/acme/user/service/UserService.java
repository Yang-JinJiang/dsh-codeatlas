package com.acme.user.service;

import java.util.List;

public interface UserService {
    List<Object> page(Integer page, Integer size);
    Object findById(Long id);
    Object save(Object dto);
}
